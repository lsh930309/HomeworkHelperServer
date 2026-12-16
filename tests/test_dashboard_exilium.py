"""EXILIUM 합성 백업과 격리 DB로 첫 가져오기와 선택한 발주만 보완하는 경계를 확인한다."""
import base64
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from types import SimpleNamespace
import gzip
from io import BytesIO
import json
import sys
from unittest.mock import MagicMock

import pytest
import requests

from src.core import gacha_exilium_backup
from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_history_storage import PATH, client, records


OWNER = dict(game="gfl2", server="haoplay-kr", uid="123456")
OTHER = dict(OWNER, uid="983456")
STAMP = 1733625317
ITEMS = [10012, 1038, 10012, 10012, 10013, 10011, 10014, 10012, 10012, 1066]


def row(item=10012, *, owner=OWNER, **fields):
    return {
        "uid": owner["uid"], "server": owner["server"], "type_id": 3, "pool_id": 142001,
        "item": item, "time": STAMP, "rarity": 5 if item == 1066 else 3, **fields,
    }


def backup(*rows, second=False):
    pulls = {}
    for record in rows:
        pulls.setdefault(str(record["type_id"]), []).append(record)

    def profile(key, active, by_type):
        return {
            "profile": {"id": key, "name": "원래 설정", "active": active},
            "pulls": by_type, "inventory": {}, "stats": {}, "achievements": [], "planner": [],
        }

    profiles = {"first": profile("first", True, pulls)}
    if second:
        profiles["second"] = profile("second", False, {"3": [row(owner=OTHER)]})
    return {"version": 1, "state": {"profilesData": profiles, "marker": 2**53 + 1}}


API = PATH + "/exilium/"
SELECTED = dict(server=OWNER["server"], uid_masked="••••3456")
FIRST = row(time=STAMP - 10, pool_id=141001, pull_number=1, pity4=1, pity5=1, isFirstGuarantee=False)
NEXT = row(pull_number=2, pity4=2, pity5=2, isFirstGuarantee=False)


@pytest.fixture
def site(dashboard, monkeypatch):
    """실제 Firefox와 사이트는 사용하지 않는다. 호스트의 요청·저장·재조회는 실제 경로다."""
    from src.core import gacha_exilium_sync
    from src.services import gacha_firefox

    browser = SimpleNamespace(data=backup(FIRST), setups=[], reads=0, writes=[], delay=[])

    @contextmanager
    def connect(*, setup=False):
        browser.setups.append(setup)
        yield None if setup else browser

    def read():
        browser.reads += 1
        return json.dumps(browser.data)

    def apply(text):
        browser.data = json.loads(text)
        browser.writes.append(browser.data)

    browser.read = read
    browser.apply = apply
    monkeypatch.setattr(gacha_firefox, "exilium_browser", connect)
    monkeypatch.setattr(gacha_exilium_backup, "transfer_exilium_backup", lambda text, *, seal: text)
    monkeypatch.setattr(gacha_exilium_sync, "time", SimpleNamespace(sleep=browser.delay.append))
    return browser


def sync(http, direction="import", *, first=False, status=200):
    payload = {"direction": direction}
    if not first:
        payload.update(SELECTED)
    response = http.post(API + "sync", json=payload, headers={"Origin": "http://testserver"})
    assert response.status_code == status, response.text
    assert "no-store" in response.headers["cache-control"]
    assert all(value not in response.text for value in (OWNER["uid"], OTHER["uid"], "원래 설정", "profilesData"))
    return response.json()


def test_dashboard_exilium_roundtrip(dashboard, site):
    ten = [row(item, pull_number=i, pity4=i if i <= 3 else i - 3, pity5=i, isFirstGuarantee=False)
           for i, item in enumerate(ITEMS, 2)]
    ten[1].update(rarity=4, wonStatus="lose")
    ten[-1].update(wonStatus="win")
    site.data = backup(FIRST, *ten)
    assert dashboard.get(DASHBOARD).json()["accounts"] == []
    assert sync(dashboard, first=True) == dict(SELECTED, changed=11, matched=0)
    assert site.reads == 1 and not site.writes
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert account["game"] == "gfl2" and not account["collection_enabled"]
    assert all(r["banner_scheme"] == "game" and r["banner_type"] == "3" for r in account["records"])
    assert [int(r["item_id"]) for r in account["records"] if r.get("order_known")] == ITEMS[::-1]
    assert len(account["records"]) == 11 and account["records"][-1]["item_id"] == str(FIRST["item"])
    before = records(dashboard, OWNER)
    assert [int(r["item_id"]) for r in before if datetime.fromisoformat(r["time"]).timestamp() == STAMP] == ITEMS
    assert "원래 설정" not in str(before)

    site.data = backup(FIRST, second=True)
    prior = dict(totalPulls=1, pullCount4=0, pullCount5=0, avgPity4=0, avgPity5=0,
                 rateupWins4=0, rateupWins5=0)
    site.data["state"]["profilesData"]["first"]["stats"] = {"3": prior, "141001": prior}
    assert sync(dashboard, "export") == dict(SELECTED, changed=10, matched=1)
    assert site.reads == 4 and len(site.writes) == 1
    expected = dict(totalPulls=11, pullCount4=1, pullCount5=1, avgPity4=3, avgPity5=11,
                    rateupWins4=0, rateupWins5=1)
    merged = backup(FIRST, *ten, second=True)
    merged["state"]["profilesData"]["first"]["stats"] = {
        "3": expected, "141001": prior, "142001": dict(expected, totalPulls=10),
    }
    assert site.data == merged
    for direction in ("import", "export"):
        assert sync(dashboard, direction) == dict(SELECTED, changed=0, matched=11)
    assert len(site.writes) == 1 and not records(dashboard, OTHER)
    assert records(dashboard, OWNER) == before


def test_missing_derived_values_prevent_an_incomplete_restore(dashboard, site):
    site.data = backup(FIRST, row())
    sync(dashboard, first=True)
    site.data = backup(FIRST)
    sync(dashboard, "export", status=409)
    assert not site.writes and len(records(dashboard, OWNER)) == 2


def test_other_banner_same_time_and_older_backup_do_not_overwrite_history(dashboard, site):
    newer = row(1066)
    site.data = backup(newer, row(type_id=4, pool_id=24001))
    assert sync(dashboard, first=True)["changed"] == 2
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert {r["banner_type"] for r in account["records"]} == {"3", "4"}
    site.data = backup(row(time=STAMP - 1), newer, second=True)
    assert sync(dashboard) == dict(SELECTED, changed=1, matched=1)
    assert len(records(dashboard, OWNER)) == 3 and not records(dashboard, OTHER)


@pytest.mark.parametrize("change", [
    {"pool_id": 142002}, {"item": 10015}, {"rarity": 4}, {"repeat": True},
])
def test_same_second_conflict_blocks_other_additions_and_export(dashboard, site, change):
    site.data = backup(row())
    sync(dashboard, first=True)
    before = records(dashboard, OWNER)
    same_time = [row(), row()] if "repeat" in change else [{**row(), **change}]
    site.data = backup(*same_time, row(time=STAMP + 1))
    sync(dashboard, status=409)
    sync(dashboard, "export", status=409)
    assert not site.writes and records(dashboard, OWNER) == before


def test_active_dashboard_owner_cannot_be_replaced_by_matching_suffix(dashboard, site):
    sync(dashboard, first=True)
    for owner in (OTHER, dict(OWNER, server="haoplay-jp")):
        site.data = backup(row(owner=owner))
        for direction in ("import", "export"):
            sync(dashboard, direction, status=422)
        assert not records(dashboard, owner)
    sync(dashboard, first=True, status=422)
    assert not site.writes and len(records(dashboard, OWNER)) == 1


def test_profile_identity_and_invalid_input_are_not_inferred(dashboard, site):
    repeated = backup(row(), second=True)
    profiles = repeated["state"]["profilesData"]
    profiles["second"]["pulls"]["3"][0]["uid"] = OWNER["uid"]
    for data in (
        repeated, backup(row(), second=True), backup(row(), row(owner=OTHER)), backup(row(server="")),
        backup(row(uid=None)), {"state": {"profilesData": {}}},
        {"version": 2, "timestamp": STAMP * 1000, "data": "원래 설정"},
    ):
        site.data = data
        sync(dashboard, first=True, status=422)
    assert dashboard.get(DASHBOARD).json()["accounts"] == []


@pytest.mark.parametrize("change", [{"time": STAMP * 1000}, {"time": True}, {"item": None}, {"rarity": "4"}])
def test_invalid_record_does_not_save_a_partial_import(dashboard, change):
    data = backup(row(), {**row(time=STAMP + 1), **change})
    payload = {**OWNER, "data": data}
    for path in (PATH + "/preview", PATH):
        assert dashboard.post(path, json=payload).status_code == 422
    assert not records(dashboard, OWNER)


def test_custom_procurement_counts_per_round_and_holds_missing_history(dashboard, site):
    first = row(type_id=6, pool_id=61001, time=STAMP - 1, pull_number=1, pity4=1, pity5=1,
                isFirstGuarantee=False)
    following = row(1066, type_id=6, pool_id=61002, pull_number=2, pity4=1, pity5=1,
                    isFirstGuarantee=True, wonStatus="guarantee")
    site.data = backup(first, following)
    sync(dashboard, first=True)
    site.data = backup(first)
    assert sync(dashboard, "export")["changed"] == 1
    merged = site.data["state"]["profilesData"]["first"]
    assert merged["pulls"]["6"] == [first, following]
    assert merged["stats"]["61002"]["avgPity5"] == 1
    assert merged["stats"]["6"]["rateupWins5"] == 0
    site.data = backup(following)
    sync(dashboard, "export", status=409)
    assert len(site.writes) == 1


def test_exilium_open_and_seal_only_exchange_explicit_backups(dashboard, monkeypatch):
    original = backup(row(pull_number=1, pity4=1, pity5=1, isFirstGuarantee=False))
    packed = base64.b64encode(gzip.compress(json.dumps(original).encode())).decode()
    body = json.dumps(packed).encode()
    envelope = {"version": 2, "timestamp": STAMP * 1000, "data": "synthetic"}
    replies = [
        b'0:{"a":"$@1"}\n10:T' + f"{len(body):x},".encode() + body + b'1:"$10"\n',
        b'0:{"a":"$@1"}\n1:"sealed"\n',
        b'0:{"a":"$@1"}\n10:Tfff,broken',
    ]
    calls = []

    def exchange(session, url, **options):
        assert url == "https://exilium.xyz/settings"
        assert options["allow_redirects"] is False
        assert not session.trust_env
        headers = {k.lower() for k in options["headers"]}
        assert not headers.intersection({"authorization", "cookie"})
        calls.append(json.loads(options["data"]))
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "text/x-component"
        response.raw = BytesIO(replies.pop(0))
        return response

    monkeypatch.setattr(requests.Session, "post", exchange)
    opened = gacha_exilium_backup.transfer_exilium_backup(json.dumps(envelope), seal=False)
    assert json.loads(opened) == original
    assert calls == [["synthetic"]]
    sealed = json.loads(gacha_exilium_backup.transfer_exilium_backup(opened, seal=True))
    assert sealed["data"] == "sealed" and sealed["version"] == 2
    assert type(sealed["timestamp"]) is int and 10**12 <= sealed["timestamp"] < 10**13
    encoded, = calls[1]
    assert json.loads(gzip.decompress(base64.b64decode(json.loads(encoded)))) == original
    with pytest.raises(LookupError):
        gacha_exilium_backup.transfer_exilium_backup(json.dumps(envelope), seal=False)
    assert len(calls) == 3
    assert dashboard.get(DASHBOARD).json()["accounts"] == []


def test_connect_does_not_sync_and_only_local_dashboard_can_start_work(dashboard, site):
    for action, valid in (("connect", {}), ("sync", {"direction": "import"})):
        for extra in ({"origin": "https://other.invalid"}, {"sec-fetch-site": "cross-site"},
                      {"host": "other.invalid"}):
            response = dashboard.post(API + action, headers=extra, json=valid)
            assert response.status_code == 403 and "no-store" in response.headers["cache-control"]
        assert dashboard.post(API + action, json=dict(valid, backup="원래 설정")).status_code == 422
        assert dashboard.post(API + action, content=json.dumps(valid)).status_code == 422
    for action in ("profiles", "preview", "import", "export", "open", "seal", "compare"):
        assert dashboard.post(API + action, json={}).status_code == 404
    for payload in ({"direction": "export"}, {"direction": "import", "server": "haoplay-kr"}):
        assert dashboard.post(API + "sync", json=payload).status_code == 422
    assert dashboard.post(API + "sync", headers={"content-type": "application/json"},
                          content='{"direction":"export","direction":"import"}').status_code == 422
    assert not site.setups
    assert dashboard.post(API + "connect", json={}).json() == {"connected": True}
    assert site.setups == [True] and not site.reads and not site.writes
    assert not records(dashboard, OWNER)


@pytest.mark.parametrize("error,status", [(BlockingIOError, 409), (FileNotFoundError, 503), (OSError, 502)])
def test_browser_failure_does_not_report_success_or_disclose_input(dashboard, monkeypatch, error, status):
    from src.services import gacha_firefox

    def failed(*, setup=False):
        raise error("원래 설정")

    monkeypatch.setattr(gacha_firefox, "exilium_browser", failed)
    sync(dashboard, first=True, status=status)
    assert not records(dashboard, OWNER)


def test_host_change_between_preview_and_save_is_not_overwritten(dashboard, site, monkeypatch):
    from src.data import crud

    site.data = backup(FIRST, NEXT)
    sync(dashboard, first=True)
    site.data = backup(FIRST, NEXT, row(time=STAMP + 1), row(time=STAMP + 2))
    original = crud.import_gacha_history

    def import_with_intervening_write(db, **kwargs):
        result = original(db, **kwargs)
        if "expected" not in kwargs:
            crud.save_gacha_history(db, **OWNER, data=backup(row(time=STAMP + 1)))
        return result

    monkeypatch.setattr(crud, "import_gacha_history", import_with_intervening_write)
    sync(dashboard, status=409)
    assert len(records(dashboard, OWNER)) == 3
    assert not site.writes


def test_original_changed_before_site_apply(dashboard, site):
    site.data = backup(FIRST, NEXT)
    sync(dashboard, first=True)
    source = json.dumps(backup(FIRST))
    snapshots = iter([source, source.replace(str(2**53 + 1), str(2**53))])
    site.read = lambda: next(snapshots)
    sync(dashboard, "export", status=409)
    assert not site.writes


@pytest.mark.parametrize("problem", ["response_lost", "delayed", "different_profile"])
def test_never_retry_site_apply_only_recheck_the_result(dashboard, site, problem):
    site.data = backup(FIRST, NEXT)
    sync(dashboard, first=True)
    site.data = backup(FIRST, second=True)
    apply, read = site.apply, site.read

    def apply_once(text):
        apply(text)
        if problem == "response_lost":
            raise OSError("원래 설정")
        if problem == "different_profile":
            del site.data["state"]["profilesData"]["second"]

    def read_after_delay():
        if problem == "delayed" and site.writes and not site.delay:
            return json.dumps(backup(FIRST))
        return read()

    site.apply, site.read = apply_once, read_after_delay
    result = sync(dashboard, "export", status=200 if problem == "delayed" else 502)
    assert len(site.writes) == 1
    if problem == "delayed":
        assert result["changed"] == 1 and len(site.delay) == 1
    assert len(records(dashboard, OWNER)) == 2


@pytest.mark.parametrize("site,url", [
    (None, "https://exilium.xyz/ko/settings"),
    ("stardb", "https://stardb.gg/ko/account"),
    ("rngmoe", "https://zzz.rng.moe/en/settings"),
])
def test_gacha_setup_waits_for_the_designated_window_and_reuses_only_it(
    resource_test_isolation, monkeypatch, tmp_path, site, url,
):
    from src.services import gacha_firefox as service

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
    open_browser = service.exilium_browser if site is None else partial(service.zzz_browser, site)
    with pytest.raises(FileNotFoundError), open_browser():
        pytest.fail("최초 연결 전 다른 프로필을 사용했습니다.")
    fx.launch_persistent_context.assert_not_called()
    with open_browser(setup=True):
        assert page.wait_for_event.call_args.args == ("close",)
        assert page.goto.call_args.args == (url,)
        context.new_page.assert_not_called()
        with pytest.raises(BlockingIOError), service.exilium_browser(setup=True):
            pytest.fail("전용 프로필 동시 진입")
    expected.mkdir(parents=True, exist_ok=True)
    with open_browser():
        pass
    first, second = fx.launch_persistent_context.call_args_list
    assert first.args == second.args == (expected,)
    assert first.kwargs["headless"] is False and second.kwargs["headless"] is True
    assert context.close.call_count == 2


@pytest.mark.parametrize("ok", [True, False])
def test_exilium_page_only_reads_site_backup_and_never_repeats_apply(resource_test_isolation, tmp_path, ok):
    from src.services.gacha_firefox import _ExiliumPage

    text = json.dumps({"version": 2, "timestamp": STAMP * 1000, "data": "synthetic"})
    source = tmp_path / "synthetic"
    source.write_text(text, encoding="utf-8")
    page = MagicMock(url="https://exilium.xyz/ko/settings")
    download = page.expect_download.return_value.__enter__.return_value.value
    download.suggested_filename = "exilium-xyz-synthetic.json"
    download.url = "blob:https://exilium.xyz/synthetic"
    download.path.return_value = source
    browser = _ExiliumPage(page)
    assert browser.read() == text
    download.url = "blob:https://other.invalid/synthetic"
    with pytest.raises(OSError):
        browser.read()
    assert download.delete.call_count == 2
    download.path.assert_called_once()

    toast = page.get_by_text.return_value
    toast.inner_text.return_value = "Backup imported successfully" if ok else "Failed to import backup"
    if ok:
        browser.apply(text)
    else:
        with pytest.raises(OSError):
            browser.apply(text)
    with pytest.raises(OSError):
        browser.apply(text)
    attach = page.locator.return_value.locator.return_value.set_input_files
    attach.assert_called_once()
    assert attach.call_args.args[0]["buffer"] == text.encode("utf-8")
