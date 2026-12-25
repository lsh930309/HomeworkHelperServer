"""합성 사이트와 격리 DB로 젠존제 동기화의 계정·쓰기·재조회 경계를 확인한다."""
from contextlib import contextmanager
from copy import deepcopy
from functools import partial
import json
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from src.core import gacha_catalog_sources
from src.services import gacha_firefox
from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_dashboard_zzz_transfer import selected
from test_gacha_history import rng_signal
from test_gacha_history_import import shifted_backups
from test_gacha_history_storage import PATH, client, records, save
from test_gacha_rngmoe import STAMP, backup, config, site_row, store
from test_gacha_stardb import FIRST, SECOND, THIRD, OWNER, export, pull


API = PATH + "/zzz/"
OTHER = dict(OWNER, uid="987656789")


@pytest.fixture
def site(selected, monkeypatch):
    from src.core import gacha_zzz_sync

    browser = SimpleNamespace(data=None, opens=[], delay=[])

    @contextmanager
    def connect(site, *, setup=False):
        browser.opens.append((site, setup))
        yield None if setup else browser

    def restore(text):
        browser.data = json.loads(text)

    browser.read = Mock(side_effect=lambda: json.dumps(browser.data))
    browser.apply = Mock(side_effect=restore)
    monkeypatch.setattr(gacha_firefox, "zzz_browser", connect)
    monkeypatch.setattr(gacha_zzz_sync, "time", SimpleNamespace(sleep=browser.delay.append))
    return browser


def check(response, status):
    assert response.status_code == status, response.text
    assert "no-store" in response.headers["cache-control"]
    assert not any(secret in response.text for secret in (
        OWNER["uid"], OTHER["uid"], FIRST, SECOND, THIRD, "비밀설정", "다른프로필", "profiles", "backup",
    ))
    return response.json()


def sync(http, selected, site, direction, status=200):
    body = dict(selected, site=site, direction=direction)
    result = check(http.post(API + "sync", json=body, headers={"Origin": "http://testserver"}), status)
    if status == 200:
        assert result.pop("server") == selected["server"]
        assert result.pop("uid_masked") == selected["uid_masked"]
    return result


def test_stardb_shifted_roundtrip(dashboard, selected, site):
    # 101은 8시간 차, 102는 일치, 103은 호스트에만, 104는 StarDB에만 있다.
    wake = dashboard.app.state.gacha_catalog_wakeup = Event()
    site.data, remote = shifted_backups(OWNER)
    assert sync(dashboard, selected, "rngmoe", "import") == dict(changed=3, matched=0, held=0)
    assert wake.is_set()
    wake.clear()
    before = records(dashboard, OWNER)
    site.apply.assert_not_called()

    def submit(text):
        profile, = json.loads(text)["data"]["profiles"].values()
        assert profile["bindUid"] == int(OWNER["uid"])
        assert profile["stores"]["0"]["items"] == {"2001": [
            {"uid": "103", "id": 1401, "timestamp": STAMP * 1000},
        ]}
        site.data["nap"][0]["list"].append(site_row("103", "2"))

    site.data = remote
    site.apply.side_effect = submit
    assert sync(dashboard, selected, "stardb", "export") == dict(changed=1, matched=1, held=1)
    assert sync(dashboard, selected, "stardb", "export") == dict(changed=0, matched=2, held=1)
    site.apply.assert_called_once()
    assert not wake.is_set()
    assert records(dashboard, OWNER) == before
    assert sync(dashboard, selected, "stardb", "import") == dict(changed=1, matched=3, held=0)
    after = records(dashboard, OWNER)
    assert all(row in after for row in before)
    added, = [row for row in after if row not in before]
    assert added["record_id"] == "104" and added["source"] == "stardb"
    assert wake.is_set()
    wake.clear()
    assert sync(dashboard, selected, "stardb", "import") == dict(changed=0, matched=4, held=0)
    assert not wake.is_set()
    assert records(dashboard, OWNER) == after
    assert site.opens == [("rngmoe", False)] + [("stardb", False)] * 4
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert account["collection_enabled"] and len(account["records"]) == 4


@pytest.mark.parametrize("name", ["stardb", "rngmoe"])
def test_connect_and_sync_accept_only_local_dashboard_requests(dashboard, selected, site, name):
    for action, body in (("connect", {}), ("sync", dict(selected, direction="import"))):
        request = dict(body, site=name)
        for headers in ({"Origin": "https://other.invalid"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Host": "other.invalid"}):
            check(dashboard.post(API + action, json=request, headers=headers), 403)
        for invalid in (body, dict(body, site="unknown"), dict(request, backup="비밀설정"),
                        dict(request, uid=OWNER["uid"])):
            check(dashboard.post(API + action, json=invalid), 422)
        check(dashboard.post(API + action, content=json.dumps(request)), 422)
        duplicate = '{"site":"rngmoe",' + json.dumps(request)[1:]
        check(dashboard.post(API + action, content=duplicate, headers={"Content-Type": "application/json"}), 422)
    for invalid in ({"site": name, "direction": "import"}, dict(request, direction="both"),
                    dict(request, confirm_server=1)):
        check(dashboard.post(API + "sync", json=invalid), 422)
    assert not site.opens
    assert check(dashboard.post(API + "connect", json={"site": name}), 200) == {"connected": True}
    assert site.opens == [(name, True)]
    site.read.assert_not_called()
    site.apply.assert_not_called()
    assert not records(dashboard, OWNER)


@pytest.mark.parametrize("error,status", [(BlockingIOError, 409), (FileNotFoundError, 503), (OSError, 502)])
def test_unavailable_browser_never_discloses_input(dashboard, selected, site, monkeypatch, error, status):
    monkeypatch.setattr(gacha_firefox, "zzz_browser", Mock(side_effect=error("비밀설정")))
    sync(dashboard, selected, "stardb", "import", status)
    assert not records(dashboard, OWNER)


@pytest.mark.parametrize("direction", ["import", "export"])
def test_server_confirmation_never_overrides_account_or_source(dashboard, selected, site, direction):
    save(dashboard, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)
    before = records(dashboard, OWNER)
    site.data = export(pull(SECOND))
    sync(dashboard, dict(selected, confirm_server=False), "stardb", direction, 409)
    wrong_region = backup()
    store(wrong_region)["region"] = "prod_gf_us"
    wrong_uid = backup()
    wrong_uid["data"]["profiles"]["7"]["bindUid"] = int(OTHER["uid"])
    for name, site.data in (
        ("stardb", export(pull(SECOND), uid=int(OTHER["uid"]))),
        ("stardb", export(pull(SECOND), server="prod_gf_us")),
        ("stardb", backup()), ("rngmoe", export(pull(SECOND))),
        ("rngmoe", wrong_region), ("rngmoe", wrong_uid),
    ):
        sync(dashboard, selected, name, direction, 422)
    site.apply.assert_not_called()
    assert records(dashboard, OWNER) == before
    assert not records(dashboard, OTHER)


@pytest.mark.parametrize("direction", ["import", "export"])
def test_site_change_while_syncing_prevents_writes(dashboard, selected, site, direction):
    save(dashboard, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)
    before = records(dashboard, OWNER)
    site.read.side_effect = [json.dumps(export(pull(key))) for key in (SECOND, THIRD)]
    sync(dashboard, selected, "stardb", direction, 409)
    assert records(dashboard, OWNER) == before
    site.apply.assert_not_called()


@pytest.mark.parametrize("change", ["account", "history"])
def test_host_change_during_site_read_prevents_stale_write(dashboard, selected, site, change):
    from src.data import crud, database

    def second_read():
        with database.SessionLocal() as db:
            if change == "account":
                crud.set_gacha_history_target(db, "zzz", {"server": OTHER["server"], "uid": OTHER["uid"]})
            else:
                crud.save_gacha_history(db, **OWNER, data=export(pull(THIRD), server=OWNER["server"]))
        return json.dumps(site.data)

    if change == "history":
        save(dashboard, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)
    site.data = export(pull(SECOND))
    site.read.side_effect = lambda: second_read() if site.read.call_count == 2 else json.dumps(site.data)
    sync(dashboard, selected, "stardb", "import" if change == "account" else "export", 409)
    expected = set() if change == "account" else {FIRST, THIRD}
    assert {row["record_id"] for row in records(dashboard, OWNER)} == expected
    assert not records(dashboard, OTHER)
    site.apply.assert_not_called()


def test_import_conflict_preserves_all_originals(dashboard, selected, site):
    save(dashboard, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)
    original = records(dashboard, OWNER)
    site.data = export(pull(SECOND), pull(FIRST, item_id="14140"))
    sync(dashboard, selected, "stardb", "import", 409)
    assert records(dashboard, OWNER) == original
    site.apply.assert_not_called()


def test_import_checks_database_after_reported_write(dashboard, selected, site, monkeypatch):
    from src.data import crud

    # 저장 성공 응답만으로는 새 기록이 실제 조회된다는 보장이 없다.
    append = Mock(return_value=1)
    monkeypatch.setattr(crud, "_append_gacha_history", append)
    site.data = export(pull(FIRST), server=OWNER["server"])
    sync(dashboard, dict(selected, confirm_server=False), "stardb", "import", 502)
    append.assert_called_once()
    assert not records(dashboard, OWNER)
    site.apply.assert_not_called()


@pytest.mark.parametrize("problem", ["missing", "lost", "changed", "unexpected", "profile", "session"])
def test_stardb_requires_all_new_rows_and_preserved_originals(dashboard, selected, site, problem):
    save(dashboard, OWNER, export(pull(FIRST), pull(SECOND), server=OWNER["server"]), 2)
    site.data = export(pull(THIRD))
    before = records(dashboard, OWNER)

    def submit(_text):
        if problem == "session":
            site.read.side_effect = OSError("비밀설정")
            return
        profile = site.data["nap"][0]
        rows = profile["list"]
        rows.extend([pull(FIRST), pull(SECOND)])
        if problem == "missing":
            rows.pop()
        elif problem == "lost":
            rows.pop(0)
        elif problem == "changed":
            rows[0]["name"] = "변경"
        elif problem == "unexpected":
            rows.append(pull("777"))
        elif problem == "profile":
            profile["lang"] = "en-us"

    site.apply.side_effect = submit
    sync(dashboard, selected, "stardb", "export", 502)
    site.apply.assert_called_once()
    assert records(dashboard, OWNER) == before


@pytest.fixture
def rng(dashboard, site, monkeypatch):
    save(dashboard, OWNER, export(site_row(FIRST, "2"), server=OWNER["server"]), 1)
    site.data = backup()
    site.data["data"]["profiles"]["4"].update(actionIdx=7, settings=[True, 2**53 + 1, "비밀설정"])
    store(site.data)["items"]["2001"] = [rng_signal(
        uid=THIRD, gachaType=2001, gacha=2101, id=1401, rarity=4, timestamp=STAMP * 1000 + 123, result=1,
    )]
    store(site.data)["gachaTypes"]["2001"] = {"id": 2001, "lastItemId": THIRD}
    site.config = Mock(side_effect=config)
    monkeypatch.setattr(gacha_catalog_sources, "rngmoe_config", site.config)
    return site


def test_rng_full_restore_and_delayed_read_preserve_other_profile(dashboard, selected, rng):
    before = records(dashboard, OWNER)
    original = deepcopy(rng.data)

    def read():
        if rng.apply.called:
            if not rng.delay:
                return json.dumps(original)
            rng.data["data"]["actionIdx"] += 1
        return json.dumps(rng.data)

    rng.read.side_effect = read
    account = {k: selected[k] for k in ("server", "uid_masked")}
    assert sync(dashboard, account, "rngmoe", "export") == dict(changed=1, matched=0, held=0)
    assert len(rng.delay) == 1
    result = json.loads(rng.apply.call_args.args[0])
    new, existing = store(result)["items"]["2001"]
    assert (new["uid"], new["id"], new["timestamp"]) == (FIRST, 1401, STAMP * 1000)
    assert (existing["uid"], existing["timestamp"]) == (THIRD, STAMP * 1000 + 123)
    for key in ("items", "gachaTypes", "gachaBanners"):
        store(result)[key] = store(original)[key]
    assert result == original
    assert records(dashboard, OWNER) == before
    assert sync(dashboard, account, "rngmoe", "export") == dict(changed=0, matched=1, held=0)
    assert sync(dashboard, account, "rngmoe", "import") == dict(changed=1, matched=1, held=0)
    assert {row["record_id"] for row in records(dashboard, OWNER)} == {FIRST, THIRD}
    rng.config.assert_called_once_with()
    rng.apply.assert_called_once()


@pytest.mark.parametrize("problem", ["config", "held", "stale", "precision"])
def test_rng_unsafe_restore_never_submits_partial_data(dashboard, selected, rng, problem):
    before = records(dashboard, OWNER)
    if problem == "config":
        rng.config.side_effect = OSError("비밀설정")
    elif problem == "held":
        save(dashboard, OWNER, export(site_row(SECOND, "7"), server=OWNER["server"]), 1)
        before = records(dashboard, OWNER)
    elif problem == "precision":
        text = json.dumps(rng.data).replace(str(2**53 + 1), "0.12345678901234567891")
        rng.read.side_effect = lambda: text
    else:
        other = deepcopy(rng.data)
        other["data"]["profiles"]["4"]["settings"][0] = 1
        rng.read.side_effect = [json.dumps(rng.data), json.dumps(other)]
    sync(dashboard, selected, "rngmoe", "export", 502 if problem == "config" else 409)
    if problem == "held":
        rng.config.assert_not_called()
    rng.apply.assert_not_called()
    assert records(dashboard, OWNER) == before


@pytest.mark.parametrize("problem", ["old", "lost_response", "profile", "nested_index", "bool", "integer",
                                     "order", "existing_row"])
def test_rng_only_data_action_index_may_change_after_restore(dashboard, selected, rng, problem):
    before = records(dashboard, OWNER)

    def restore(text):
        if problem == "old":
            return
        rng.data = json.loads(text)
        profiles = rng.data["data"]["profiles"]
        other = profiles["4"]
        if problem == "lost_response":
            raise OSError("비밀설정")
        if problem == "profile":
            del profiles["4"]
        elif problem == "nested_index":
            other["actionIdx"] += 1
        elif problem == "bool":
            other["settings"][0] = 1
        elif problem == "integer":
            other["settings"][1] -= 1
        elif problem == "order":
            other["settings"].reverse()
        elif problem == "existing_row":
            store(rng.data)["items"]["2001"][1]["timestamp"] -= 123

    rng.apply.side_effect = restore
    sync(dashboard, selected, "rngmoe", "export", 502)
    rng.apply.assert_called_once()
    assert records(dashboard, OWNER) == before


@pytest.mark.parametrize("reply", ["", None])
def test_stardb_page_never_retries_submission(resource_test_isolation, reply):
    page = MagicMock(url="https://stardb.gg/ko/account")
    browser = gacha_firefox._StarDBPage(page)
    source = json.dumps(export(pull(FIRST)))
    page.evaluate.side_effect = [source, reply]
    assert browser.read() == source
    assert page.evaluate.call_args.args[1]["body"] is None
    with pytest.raises(ValueError):
        browser.apply("a" * (5 * 1024 * 1024))
    # 전체 UID와 긴 문자열 ID가 들어 있는 원문이 그대로 사이트 함수에 전달되어야 한다.
    text = json.dumps({"data": {"profiles": {"1": {"bindUid": int(OWNER["uid"]), "key": SECOND}}}})
    if reply is None:
        with pytest.raises(OSError):
            browser.apply(text)
    else:
        browser.apply(text)
    assert json.loads(page.evaluate.call_args.args[1]["body"]) == {"data": text, "profile": 1}
    with pytest.raises(OSError):
        browser.apply(text)
    page.url = "https://other.invalid/ko/account"
    with pytest.raises(OSError):
        browser.read()
    assert page.evaluate.call_count == 2


def test_rng_page_checks_download_source_and_reopens_after_one_restore(resource_test_isolation, tmp_path):
    page = MagicMock(url="https://zzz.rng.moe/en/settings")
    browser = gacha_firefox._RngMoePage(page)
    source = tmp_path / "synthetic.json"
    text = json.dumps(backup())
    source.write_text(text, encoding="utf-8")
    download = page.expect_download.return_value.__enter__.return_value.value
    download.suggested_filename = "zzz-rngmoe-backup_2026-12-6.json"
    download.url = "blob:https://other.invalid/synthetic"
    download.path.return_value = source
    with pytest.raises(OSError):
        browser.read()
    download.path.assert_not_called()
    download.url = "blob:https://zzz.rng.moe/synthetic"
    assert browser.read() == text
    browser.apply(text)
    with pytest.raises(OSError):
        browser.apply(text)
    field = page.locator.return_value.locator.return_value.set_input_files
    field.assert_called_once()
    assert field.call_args.args[0]["buffer"] == text.encode()
    assert browser.read() == text
    assert page.reload.called
    assert download.delete.call_count == 3


@pytest.mark.parametrize("name,url", [
    ("stardb", "https://stardb.gg/ko/account"),
    ("rngmoe", "https://zzz.rng.moe/en/settings"),
])
def test_gacha_setup_waits_for_the_designated_window_and_reuses_only_it(
    resource_test_isolation, monkeypatch, tmp_path, name, url,
):
    service = gacha_firefox
    # 모듈에 실제 실행 파일·환경·Playwright를 노출하지 않고 전용 창 수명만 검사한다.
    fx = MagicMock()
    fx.executable_path = str(tmp_path / "fake-browser")
    (tmp_path / "fake-browser").touch()
    context = fx.launch_persistent_context.return_value
    page = MagicMock(url="about:blank")
    page.goto.side_effect = lambda url, **_: setattr(page, "url", url)
    context.pages = [page]
    playwright = MagicMock()
    playwright.return_value.__enter__.return_value.firefox = fx
    fake = SimpleNamespace(sync_playwright=playwright, Error=RuntimeError)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    monkeypatch.setattr(service, "os", SimpleNamespace(name="nt", environ={"LOCALAPPDATA": str(tmp_path)}))
    monkeypatch.setattr(service, "is_testbench_mode", lambda: False)
    expected = tmp_path / service.DEFAULT_APP_NAME / "exilium-firefox"
    open_browser = partial(service.zzz_browser, name)
    with pytest.raises(FileNotFoundError), open_browser():
        pytest.fail("최초 연결 전 다른 프로필을 사용했습니다.")
    fx.launch_persistent_context.assert_not_called()
    with open_browser(setup=True):
        assert page.wait_for_event.call_args.args == ("close",)
        assert page.goto.call_args.args == (url,)
        context.new_page.assert_not_called()
        with pytest.raises(BlockingIOError), open_browser(setup=True):
            pytest.fail("전용 프로필 동시 진입")
    expected.mkdir(parents=True, exist_ok=True)
    with open_browser():
        pass
    first, second = fx.launch_persistent_context.call_args_list
    assert first.args == second.args == (expected,)
    assert first.kwargs["headless"] is False and second.kwargs["headless"] is True
    assert context.close.call_count == 2
