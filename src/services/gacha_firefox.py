"""Windows 호스트의 EXILIUM 전용 Firefox에서 설정 화면의 백업 기능만 연결한다."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sys
import threading

from src.core.gacha_history import MAX_BACKUP_BYTES, parse_backup_json
from src.utils.app_paths import DEFAULT_APP_NAME, is_testbench_mode


_SETTINGS = "https://exilium.xyz/ko/settings"
_PROFILE_LOCK = threading.Lock()
_TAB = "button[role=tab][id$='-trigger-sync_backup']"
_PANEL = "div[role=tabpanel][id$='-content-sync_backup'][data-state=active]"


def _check_backup(raw: bytes) -> str:
    if len(raw) > MAX_BACKUP_BYTES:
        raise ValueError
    text = raw.decode("utf-8-sig")
    data = parse_backup_json(text)
    if (data.get("version") != 2 or not isinstance(data.get("data"), str)
            or not data["data"] or type(data.get("timestamp")) is not int):
        raise ValueError
    return text


class _ExiliumPage:
    def __init__(self, page):
        self.page = page
        self.applied = False

    def _check_page(self):
        if self.page.url.rstrip("/") != _SETTINGS:
            raise OSError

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
        with self.page.expect_download(timeout=30_000) as pending:
            button.click()
        download = pending.value
        try:
            self._check_page()
            if (not download.url.startswith("blob:https://exilium.xyz/")
                    or not re.fullmatch(r"exilium-xyz-[^/\\]+\.json", download.suggested_filename)):
                raise OSError
            with download.path().open("rb") as stream:
                return _check_backup(stream.read(MAX_BACKUP_BYTES + 1))
        finally:
            download.delete()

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


@contextmanager
def exilium_browser(*, setup=False):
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
                    page.goto(_SETTINGS, wait_until="domcontentloaded", timeout=30_000)
                    browser = _ExiliumPage(page)
                    if setup:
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
