"""Windows 호스트의 가챠 전용 Firefox에서 사이트별 백업 기능만 연결한다."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys
import threading

from src.core.gacha_history import MAX_BACKUP_BYTES, parse_backup_json
from src.utils.app_paths import DEFAULT_APP_NAME, is_testbench_mode


_PROFILE_LOCK = threading.Lock()
_TAB = "button[role=tab][id$='-trigger-sync_backup']"
_PANEL = "div[role=tabpanel][id$='-content-sync_backup'][data-state=active]"
_STARDB_POST_LIMIT = 5 * 1024 * 1024


def _check_backup(raw: bytes) -> str:
    if len(raw) > MAX_BACKUP_BYTES:
        raise ValueError
    text = raw.decode("utf-8-sig")
    data = parse_backup_json(text)
    if (data.get("version") != 2 or not isinstance(data.get("data"), str)
            or not data["data"] or type(data.get("timestamp")) is not int):
        raise ValueError
    return text


class _BackupPage:
    url: str

    def __init__(self, page):
        self.page = page
        self.applied = False

    def _check_page(self):
        if self.page.url.rstrip("/") != self.url:
            raise OSError

    def _download(self, button, blob_prefix, filename) -> bytes:
        self._check_page()
        with self.page.expect_download(timeout=30_000) as pending:
            button.click()
        download = pending.value
        try:
            self._check_page()
            if (not download.url.startswith(blob_prefix)
                    or not re.fullmatch(filename, download.suggested_filename)):
                raise OSError
            with download.path().open("rb") as stream:
                raw = stream.read(MAX_BACKUP_BYTES + 1)
            if len(raw) > MAX_BACKUP_BYTES:
                raise ValueError
            return raw
        finally:
            download.delete()


class _ExiliumPage(_BackupPage):
    url = "https://exilium.xyz/ko/settings"

    def panel(self):
        self._check_page()
        panel = self.page.locator(_PANEL)
        if not panel.is_visible():
            self.page.locator(_TAB).click()
        panel.wait_for(state="visible")
        self._check_page()
        return panel

    def read(self) -> str:
        button = self.panel().locator(
            "button:has(+ form input#backup-file)", has_text=re.compile(r"^\s*Export Backup\s*$", re.I),
        )
        return _check_backup(self._download(button, "blob:https://exilium.xyz/", r"exilium-xyz-[^/\\]+\.json"))

    def apply(self, backup: str) -> None:
        if self.applied:
            raise OSError
        raw = backup.encode("utf-8")
        _check_backup(raw)
        field = self.panel().locator("form input#backup-file")
        status = self.page.get_by_text(re.compile(r"^(Backup imported successfully|Failed to import backup)$"))
        status.wait_for(state="hidden")
        self._check_page()
        # 파일 선택 직후 복원이 시작된다. 응답을 잃어도 이 작업에서 재전송하지 않는다.
        self.applied = True
        field.set_input_files({"name": "exilium-xyz-host.json", "mimeType": "application/json", "buffer": raw})
        status.wait_for(state="visible", timeout=30_000)
        self._check_page()
        if status.inner_text().strip() != "Backup imported successfully":
            raise OSError


class _StarDBPage(_BackupPage):
    url = "https://stardb.gg/ko/account"

    def _request(self, body=None) -> str:
        self._check_page()
        # 로그인은 Firefox만 소유한다. 요청과 응답 모두 같은 출처에서만 처리한다.
        result = self.page.evaluate(
            """async ({body, limit}) => {
                if (location.origin !== "https://stardb.gg") return null;
                const write = body !== null;
                const path = write ? "/api/zzz/rng-signals-import" : "/api/users/me/export-uigf";
                const response = await fetch(location.origin + path, {
                    mode: "same-origin", credentials: "same-origin", redirect: "error",
                    cache: "no-store", signal: AbortSignal.timeout(30000),
                    method: write ? "POST" : "GET", body,
                    headers: write ? {"Content-Type": "application/json"} : {}
                });
                if (response.status !== 200 || response.url !== location.origin + path) return null;
                if (response.body === null) return write ? "" : null;
                const decoder = new TextDecoder("utf-8", {fatal: true});
                let text = "";
                for await (const chunk of response.body) {
                    limit -= chunk.byteLength;
                    if (limit < 0 || (write && chunk.byteLength)) return null;
                    text += decoder.decode(chunk, {stream: true});
                }
                return text + decoder.decode();
            }""",
            {"body": body, "limit": MAX_BACKUP_BYTES},
        )
        self._check_page()
        if not isinstance(result, str):
            raise OSError
        return result

    def read(self) -> str:
        text = self._request()
        if not text:
            raise OSError
        return text

    def apply(self, text: str) -> None:
        if self.applied:
            raise OSError
        body = json.dumps({"data": text, "profile": 1}, ensure_ascii=False, separators=(",", ":"))
        if len(body.encode("utf-8")) > _STARDB_POST_LIMIT:
            raise ValueError
        self.applied = True
        if self._request(body) != "":
            raise OSError


class _RngMoePage(_BackupPage):
    url = "https://zzz.rng.moe/en/settings"

    def _backups(self):
        self._check_page()
        panel = self.page.locator('div:has(> h3:text-is("Backups"))')
        panel.wait_for(state="visible")
        self._check_page()
        return panel

    def read(self) -> str:
        if self.applied:
            # 설정 화면을 다시 열어 저장된 내용을 내보낸다.
            self._check_page()
            self.page.reload(wait_until="domcontentloaded", timeout=30_000)
        button = self._backups().locator('button:text-is("Export")')
        raw = self._download(
            button, "blob:https://zzz.rng.moe/", r"zzz-rngmoe-backup_[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}\.json",
        )
        return raw.decode("utf-8-sig")

    def apply(self, text: str) -> None:
        if self.applied:
            raise OSError
        raw = text.encode("utf-8")
        if len(raw) > MAX_BACKUP_BYTES:
            raise ValueError
        panel = self._backups()
        field = panel.locator('div:has(> input[type=button][value="Import"]) > input[type=file][accept=".json"]')
        modal = self.page.locator(
            'div:has(> h2:text-is("Are you sure you want to import backup?")):has(> div > button:text-is("Cancel"))'
        )
        status = panel.locator(":scope > div.text-danger")
        status.wait_for(state="attached")
        modal.wait_for(state="hidden")
        field.wait_for(state="attached")
        self._check_page()
        self.applied = True
        field.set_input_files({"name": "zzz-rngmoe-backup.json", "mimeType": "application/json", "buffer": raw})
        modal.wait_for(state="visible")
        self._check_page()
        modal.locator('button:text-is("Confirm")').click()
        modal.wait_for(state="hidden")
        # 확인창은 FileReader보다 먼저 닫힌다. 성공할 때만 상태 요소가 제거되고
        # 사이트가 예약한 다음 이벤트 루프의 저장까지 끝난 뒤 재진입한다.
        status.wait_for(state="detached", timeout=30_000)
        self._check_page()
        self.page.evaluate("() => new Promise(resolve => setTimeout(resolve, 0))")


def exilium_browser(*, setup=False):
    return _firefox(_ExiliumPage, setup)


def zzz_browser(site, *, setup=False):
    if site == "stardb":
        return _firefox(_StarDBPage, setup)
    if site == "rngmoe":
        return _firefox(_RngMoePage, setup)
    raise ValueError


@contextmanager
def _firefox(page_type, setup):
    """연결 창은 사용자가 직접 조작한다. 동기화는 같은 전용 프로필만 재사용한다."""
    if not _PROFILE_LOCK.acquire(blocking=False):
        raise BlockingIOError
    try:
        if os.name != "nt" or is_testbench_mode() or "PYTEST_CURRENT_TEST" in os.environ:
            raise FileNotFoundError
        root = Path(os.environ.get("LOCALAPPDATA", ""))
        profile = root / DEFAULT_APP_NAME / "exilium-firefox"
        if (not root.is_absolute() or (not setup and not profile.is_dir())
                or any(p.is_symlink() or p.is_junction() for p in (profile.parent, profile))):
            raise FileNotFoundError
        try:
            from playwright.sync_api import Error as PlaywrightError, sync_playwright
        except ImportError:
            raise FileNotFoundError from None
        try:
            with sync_playwright() as playwright:
                executable = Path(playwright.firefox.executable_path)
                if (not executable.is_file() or (getattr(sys, "frozen", False)
                        and not executable.is_relative_to(Path(sys._MEIPASS) / "playwright"))):
                    raise FileNotFoundError
                context = playwright.firefox.launch_persistent_context(
                    profile, headless=not setup, accept_downloads=True, locale="ko-KR",
                )
                try:
                    pages = context.pages
                    page = pages[0] if pages and pages[0].url == "about:blank" else context.new_page()
                    page.set_default_timeout(15_000)
                    page.goto(page_type.url, wait_until="domcontentloaded", timeout=30_000)
                    browser = page_type(page)
                    if setup:
                        if page_type is _ExiliumPage:
                            browser.panel()
                        page.wait_for_event("close", timeout=600_000)
                        yield None
                    else:
                        yield browser
                finally:
                    context.close()
        except PlaywrightError:
            raise OSError from None
    finally:
        _PROFILE_LOCK.release()
