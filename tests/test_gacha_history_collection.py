"""호스트의 자동 조회부터 저장·재조회까지 합성 게임 응답만 사용한다."""

from datetime import datetime, timezone
import io
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace

import genshin
import pytest

from src.services.hoyolab import HoYoLabService
from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_history import rng_backup, rng_signal
from test_gacha_history_import import apply_preview, preview, shifted_backups
from test_gacha_history_storage import ITEMS, PATH, WUWA, client, pulls, records, save


pytestmark = pytest.mark.usefixtures("resource_test_isolation")

# SDK가 아시아로 식별하는 가상 번호다.
UID = 13 * 10**8
ACCOUNT = {"uid": str(UID), "server": "prod_gf_jp"}
OWNER = {"game": "zzz", **ACCOUNT}
CHARACTER = "GACHA_TYPE_CHARACTER_UP"


@pytest.fixture(autouse=True)
def isolated_game_process(resource_test_isolation, monkeypatch):
    from src.core import wuwa_history

    def blocked(_pid):
        raise AssertionError("실행 중인 프로세스에 접근하지 않는다.")

    monkeypatch.setattr(wuwa_history, "psutil", SimpleNamespace(Process=blocked, Error=OSError))


def signal(number, *, minute=13):
    return {
        "id": str(number), "item_id": "1420", "rarity": "A",
        "item_name": "합성", "item_type": "에이전트",
        "date": dict(year=2023, month=11, day=15, hour=6, minute=minute, second=20),
    }


class Chronicle:
    """실제 SDK의 커서·페이지·응답 모델을 쓰되 네트워크 기능은 제공하지 않는다."""

    chronicle_signal_history = genshin.Client.chronicle_signal_history
    _get_chronicle_signal_page = genshin.Client._get_chronicle_signal_page

    def __init__(self):
        self.accounts = [
            SimpleNamespace(game=genshin.Game.ZZZ, uid=UID + 1, server=ACCOUNT["server"], level=99),
            SimpleNamespace(game=genshin.Game.ZZZ, uid=UID, server=ACCOUNT["server"], level=1),
        ]
        self.pages = {(CHARACTER, 0): [signal(101)]}
        self.calls = []

    async def get_game_accounts(self):
        return self.accounts

    def get_account_timezone(self, *, game, uid):
        assert game == genshin.Game.ZZZ and uid == UID
        return 8

    async def _request_zzz_record(self, endpoint, uid, *, lang, payload, use_uid_in_payload):
        assert (endpoint, uid, use_uid_in_payload) == ("gacha_record", UID, True)
        key = (payload["gacha_type"], payload["end_id"])
        self.calls.append(key)
        rows = self.pages.get(key, [])
        if isinstance(rows, Exception):
            raise rows
        return {"gacha_item_list": rows}


@pytest.fixture
def hoyo():
    service = HoYoLabService(config=SimpleNamespace(is_configured=lambda: True))
    service._client = Chronicle()
    return service


def test_chronicle_pages_keep_identity_order_and_time(client, hoyo):
    sdk = hoyo._client
    ids = list(range(121, 100, -1))
    sdk.pages[CHARACTER, 0] = [signal(number) for number in ids[:20]]
    sdk.pages[CHARACTER, ids[19]] = [signal(ids[20])]
    data = hoyo.get_zzz_gacha_history(**ACCOUNT, is_current=lambda: True)
    assert {key for key, start in sdk.calls if not start} == {
        banner.to_chronicle_type() for banner in genshin.models.ZZZBannerType
    }
    save(client, OWNER, data, len(ids))
    rows = records(client, OWNER)
    assert [row["record_id"] for row in rows] == list(map(str, ids))
    assert {row["banner_type"] for row in rows} == {"2"}
    assert {row["item_id"] for row in rows} == {"1420"}
    moment = datetime(2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc)
    assert {datetime.fromisoformat(row["time"]) for row in rows} == {moment}
    assert records(client, {**OWNER, "uid": str(UID + 1)}) == []
    save(client, OWNER, hoyo.get_zzz_gacha_history(**ACCOUNT, is_current=lambda: True), 0)


@pytest.mark.parametrize("case", ["different_uid", "different_server", "different_game", "ambiguous"])
def test_chronicle_never_picks_another_account(hoyo, case):
    sdk = hoyo._client
    if case == "different_uid":
        sdk.accounts.pop()
    elif case == "different_server":
        sdk.accounts[-1].server = "prod_gf_us"
    elif case == "different_game":
        sdk.accounts[-1].game = genshin.Game.GENSHIN
    else:
        sdk.accounts.append(sdk.accounts[-1])
    assert hoyo.get_zzz_gacha_history(**ACCOUNT, is_current=lambda: True) is None
    assert not sdk.calls


@pytest.mark.parametrize("failure", ["expired", "repeated", "cancelled"])
def test_chronicle_discards_incomplete_pages_without_logging_details(hoyo, caplog, failure):
    sdk = hoyo._client
    sdk.pages[CHARACTER, 0] = [signal(n) for n in range(120, 100, -1)]
    sdk.pages[CHARACTER, 101] = (
        RuntimeError("PRIVATE_SYNTHETIC_ERROR") if failure == "expired" else sdk.pages[CHARACTER, 0]
    )

    def current():
        return failure != "cancelled" or (CHARACTER, 0) not in sdk.calls

    assert hoyo.get_zzz_gacha_history(**ACCOUNT, is_current=current) is None
    assert (CHARACTER, 0) in sdk.calls
    assert ((CHARACTER, 101) in sdk.calls) == (failure != "cancelled")
    assert "PRIVATE_SYNTHETIC_ERROR" not in caplog.text
    assert ACCOUNT["uid"] not in caplog.text


def register_games():
    from src.data import database, models

    with database.SessionLocal.begin() as db:
        db.add(models.Process(id="zen", name="합성", user_preset_id="zenless_zone_zero"))
        db.add(models.Process(id="wave", name="합성", user_preset_id="wuwa"))


def targets():
    from src.data import database, models

    with database.SessionLocal() as db:
        return db.query(models.GlobalSettings).one().gacha_history_targets


def target(client, owner):
    response = client.post(PATH + "/target", json=owner)
    assert response.status_code == 200, response.text
    assert response.json()["enabled"] == ("uid" in owner)


def test_first_registration_is_atomic_and_keeps_both_concurrent_choices(client, caplog):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from src.data import database, models

    register_games()
    with database.engine.begin() as connection:
        for action in ("INSERT", "UPDATE"):
            connection.exec_driver_sql(f"""
                CREATE TRIGGER fail_first_{action} BEFORE {action} ON global_settings
                WHEN NEW.gacha_history_targets <> '{{}}'
                BEGIN SELECT RAISE(ABORT, 'synthetic'); END
            """)
    assert client.post(PATH + "/target", json=OWNER).status_code == 500
    with database.SessionLocal() as db:
        assert db.query(models.GlobalSettings).count() == 0
    assert ACCOUNT["uid"] not in caplog.text
    with database.engine.begin() as connection:
        for action in ("INSERT", "UPDATE"):
            connection.exec_driver_sql(f"DROP TRIGGER fail_first_{action}")
    start = Barrier(2)

    def register(owner):
        start.wait(timeout=3)
        target(client, owner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(register, (OWNER, WUWA)))
    assert targets() == {"zzz": ACCOUNT, "wuwa": {"server": "asia", "uid": WUWA["uid"]}}


def test_targets_survive_migration_full_settings_update_and_backup(client):
    from src.api import beholder_routes
    from src.data import crud, database, models, schemas

    coordinator = beholder_routes.database_coordinator
    with database.SessionLocal.begin() as db:
        db.add(models.GlobalSettings(id=1))
    # 구버전 DB의 설정 레코드를 재현한다.
    with database.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE global_settings DROP COLUMN gacha_history_targets")
    assert database.prepare_database_startup(coordinator)
    assert targets() == {}
    register_games()
    target(client, OWNER)
    target(client, WUWA)
    expected = {"zzz": ACCOUNT, "wuwa": {"server": "asia", "uid": WUWA["uid"]}}
    with database.SessionLocal() as db:
        # 수집 대상 변경 전에 열린 설정 창의 오래된 전체 저장으로 동의가 바뀌면 안 된다.
        crud.update_settings(db, schemas.GlobalSettingsSchema(theme="dark", gacha_history_targets={}))
        assert db.query(models.GlobalSettings).one().theme == "dark"
    assert targets() == expected
    database.engine.dispose()
    assert database.prepare_database_startup(coordinator)
    assert targets() == expected
    target(client, {"game": "zzz"})
    assert targets() == {"wuwa": expected["wuwa"]}
    restored = client.post("/api/beholder/backups/restore", json={"slot": 1})
    assert restored.status_code == 200 and restored.json()["ok"]
    assert targets() == expected


def test_startup_heartbeat_loads_consent_and_submits_once(client, scheduler, monkeypatch):
    from src.gui import main_window
    from src.gui.work_coordinator import WorkResult

    register_games()
    target(client, OWNER)
    w = scheduler.window
    w._api_backoff_until = {}
    w._api_backoff_failures = {}
    enabled = {}
    w._timer_registry = SimpleNamespace(set_enabled=enabled.__setitem__, is_enabled=enabled.get)
    w._collect_runtime_heartbeat = lambda shutdown: None
    w.run_process_monitor_check = lambda: None
    w._send_runtime_heartbeat = lambda: main_window.MainWindow._send_runtime_heartbeat(w)
    w._maybe_collect_gacha_history = scheduler.tick
    monkeypatch.setattr(main_window, "request_history", lambda path: client.get(path).json())
    submit = w._submit_telemetry
    submitted = []

    def submit_signal(key, function, *args, **kwargs):
        submitted.append(key)
        if key == "gacha_targets":
            result = WorkResult("telemetry", key, 1, function(*args, **kwargs))
            main_window.MainWindow._on_background_work_result(w, result)
        elif key == "gacha_zzz":
            return submit(key, function, **kwargs)
        return 1

    w._submit_telemetry = submit_signal
    w._send_runtime_heartbeat()
    assert not submitted
    result = WorkResult("telemetry", "startup_reconcile", 1, ())
    main_window.MainWindow._on_background_work_result(w, result)
    assert submitted == ["runtime_heartbeat", "gacha_targets", "gacha_zzz"]
    w._send_runtime_heartbeat()
    assert len(scheduler.jobs) == 1
    target(client, {"game": "zzz"})
    w._send_runtime_heartbeat()
    scheduler.jobs.pop()()
    assert not scheduler.writes
    scheduler.manager.managed_processes.clear()
    w._send_runtime_heartbeat()
    assert submitted[-1] == "runtime_heartbeat"


def test_wuwa_requires_current_session_and_a_complete_group(client):
    from src.data import database, models

    register_games()
    target(client, WUWA)
    assert client.get(PATH + "/active/wuwa").json() == {}
    with database.SessionLocal.begin() as db:
        db.add(models.ProcessSession(id=7, process_id="wave", start_timestamp=100,
                                     session_status="open", session_owner="process_monitor", lease_token="first"))
    data = pulls()
    active = client.get(PATH + "/active/wuwa").json()
    assert active == {**WUWA, "process_id": "wave", "session_id": 7, "runtime_token": "first"}
    body = {**active, "data": data}
    for invalid in (
        {"runtime_token": "other"}, {"session_id": None, "runtime_token": None},
        {"process_id": "zen"}, {"data": {**data, "pulls": data["pulls"][:5]}},
    ):
        assert client.post(PATH + "/collect", json={**body, **invalid}).status_code in (409, 422)
    assert records(client, WUWA) == []
    with database.SessionLocal.begin() as db:
        db.add(models.ProcessSession(id=9, process_id="wave", start_timestamp=150,
                                     session_status="open", session_owner="process_monitor", lease_token="ambiguous"))
    assert client.get(PATH + "/active/wuwa").json() == {}
    assert client.post(PATH + "/collect", json=body).status_code == 409
    with database.SessionLocal.begin() as db:
        db.get(models.ProcessSession, 9).end_timestamp = 160
        db.get(models.ProcessSession, 7).session_status = "abandoned"
    assert client.get(PATH + "/active/wuwa").json() == {}
    assert client.post(PATH + "/collect", json=body).status_code == 409
    with database.SessionLocal.begin() as db:
        resumed = db.get(models.ProcessSession, 7)
        resumed.session_status, resumed.lease_token = "open", "resumed"
    assert client.get(PATH + "/active/wuwa").json()["runtime_token"] == "resumed"
    assert client.post(PATH + "/collect", json=body).status_code == 409
    body["runtime_token"] = "resumed"
    for inserted in (10, 0):
        assert client.post(PATH + "/collect", json=body).json()["inserted"] == inserted
    with database.SessionLocal.begin() as db:
        previous = db.get(models.ProcessSession, 7)
        previous.end_timestamp, previous.session_status = 200, "closed"
        db.add(models.ProcessSession(id=8, process_id="wave", start_timestamp=300,
                                     session_status="open", session_owner="process_monitor", lease_token="second"))
    for entry in data["pulls"]:
        entry["time"] = "2026-01-01T12:30:00+08:00"
    assert client.post(PATH + "/collect", json=body).status_code == 409
    assert [r["item_id"] for r in records(client, WUWA)] == list(map(str, ITEMS))
    body.update(session_id=8, runtime_token="second")
    assert client.post(PATH + "/collect", json=body).json()["inserted"] == 10
    assert [r["item_id"] for r in records(client, WUWA)] == list(map(str, ITEMS * 2))


def test_collection_rechecks_target_and_game_before_writing(client, hoyo):
    from src.data import database, models

    register_games()
    data = hoyo.get_zzz_gacha_history(**ACCOUNT, is_current=lambda: True)
    body = {**OWNER, "data": data, "process_id": "zen", "session_id": None, "runtime_token": None}
    for choice in (None, {**OWNER, "uid": str(UID + 1)}, {"game": "zzz"}):
        if choice:
            target(client, choice)
        assert client.post(PATH + "/collect", json=body).status_code == 409
    target(client, OWNER)
    with database.SessionLocal.begin() as db:
        db.delete(db.get(models.Process, "zen"))
    assert client.post(PATH + "/collect", json=body).status_code == 409
    assert records(client, OWNER) == []
    assert records(client, {**OWNER, "uid": str(UID + 1)}) == []


def test_collection_blocks_target_switch_until_history_commit(client, hoyo):
    from contextlib import closing
    import sqlite3
    from sqlalchemy import event
    from src.data import database

    register_games()
    target(client, OWNER)
    writes = []

    @event.listens_for(database.gacha_engine, "commit")
    def competing_target_change(connection):
        with closing(sqlite3.connect(database.db_path, timeout=0)) as host:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                host.execute("BEGIN IMMEDIATE")
            writes.append(True)

    data = hoyo.get_zzz_gacha_history(**ACCOUNT, is_current=lambda: True)
    payload = {**OWNER, "data": data, "process_id": "zen", "session_id": None, "runtime_token": None}
    assert client.post(PATH + "/collect", json=payload).json()["inserted"] > 0
    assert writes == [True]
    target(client, {"game": "zzz"})
    assert targets() == {}
    assert records(client, OWNER)


def test_stardb_time_shift_is_not_accepted_by_direct_save_or_automatic_collection(client):
    register_games()
    target(client, OWNER)
    rng, site = shifted_backups(OWNER)
    save(client, OWNER, rng, 3)
    original = records(client, OWNER)
    site["nap"][0]["server"] = OWNER["server"]
    payload = {**OWNER, "data": site}
    assert preview(client, payload)["time_shifted"] == 1
    assert client.post(PATH, json=payload).status_code == 409
    body = {**payload, "process_id": "zen", "session_id": None, "runtime_token": None}
    assert client.post(PATH + "/collect", json=body).status_code == 409
    assert records(client, OWNER) == original


def test_auto_merge_reconciles_late_rows_and_retries_without_partial_writes(client, hoyo, monkeypatch):
    from src.core import gacha_collection
    from src.services import hoyolab

    register_games()
    target(client, OWNER)
    save(client, OWNER, rng_backup(rng_signal(uid="101", timestamp=1700000000000),
                                   owner=UID, region=ACCOUNT["server"]), 1)
    inserted = []

    def post(path, payload):
        response = client.post(path, json=payload)
        inserted.append(response.json()["inserted"])
        return response.json()

    monkeypatch.setattr(gacha_collection, "request_history", post)
    monkeypatch.setattr(hoyolab, "get_hoyolab_service", lambda: hoyo)

    def poll():
        gacha_collection.collect_gacha_history(process_id="zen", **OWNER, is_current=lambda: True)

    sdk = hoyo._client
    poll()
    assert inserted == [0]
    sdk.pages.clear()
    poll()
    sdk.pages[CHARACTER, 0] = [signal(102, minute=15), signal(101), signal(100, minute=11)]
    sdk.pages["GACHA_TYPE_WEAPON_UP", 0] = RuntimeError("합성 장애")
    poll()
    assert [row["record_id"] for row in records(client, OWNER)] == ["101"]
    del sdk.pages["GACHA_TYPE_WEAPON_UP", 0]
    poll()
    poll()
    assert inserted[-2:] == [2, 0]
    assert sorted(row["record_id"] for row in records(client, OWNER)) == ["100", "101", "102"]


@pytest.mark.parametrize("game,account", [
    ("zzz", ACCOUNT), ("gfl2", {"server": "haoplay-kr", "uid": "123456"}),
])
def test_cli_asks_before_setting_or_releasing_a_target(client, monkeypatch, capsys, game, account):
    from src.data import database, models
    from tools import gacha_history_probe as probe

    register_games()
    assert client.get(PATH + "/targets").json() == {}
    with database.SessionLocal() as db:
        assert db.query(models.GlobalSettings).count() == 0
    writes = []

    def post(path, payload):
        writes.append(path)
        response = client.post(path, json=payload)
        assert response.status_code == 200
        return response.json()

    monkeypatch.setattr(probe, "_post_history", post)
    enable = ["--game", game, "--server", account["server"], "--enable-auto"]
    disable = ["--game", game, "--disable-auto"]
    for options, answer, count in (
        (enable, "취소", 0), (enable, "활성화", 1), (disable, "유지", 1), (disable, "해제", 2),
    ):
        stdin = (account["uid"] + "\n" if options == enable else "") + answer + "\n"
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        assert probe.main(options) == 0
        assert writes == [PATH + "/target"] * count
        assert client.get(PATH + "/targets").json() == ({game: account} if count == 1 else {})
        out, err = capsys.readouterr()
        assert account["uid"] not in out + err


@pytest.fixture
def scheduler(monkeypatch, hoyo):
    from src.core import gacha_collection
    from src.gui import main_window
    from src.services import hoyolab

    jobs, writes = [], []
    now = SimpleNamespace(value=1000.0)
    manager = SimpleNamespace(
        managed_processes=[SimpleNamespace(id="zen", user_preset_id="zenless_zone_zero",
                                          monitoring_path="C:/합성/ZenlessZoneZero.exe", launch_path=None)],
        global_settings=SimpleNamespace(gacha_history_targets={}),
    )

    def submit(key, function, **kwargs):
        jobs.append(lambda: function(**kwargs))
        return len(jobs)

    window = SimpleNamespace(
        _shutting_down=False, _beholder_restore_runtime_suspended=False,
        _lifecycle_shutdown_event=Event(), data_manager=manager,
        _gacha_schedules={}, _submit_telemetry=submit,
    )
    monkeypatch.setattr(main_window, "time", SimpleNamespace(monotonic=lambda: now.value))
    monkeypatch.setattr(hoyolab, "get_hoyolab_service", lambda: hoyo)
    monkeypatch.setattr(gacha_collection, "request_history", lambda path, data: writes.append(data))
    return SimpleNamespace(window=window, manager=manager, now=now, jobs=jobs, writes=writes,
                           tick=lambda: main_window.MainWindow._maybe_collect_gacha_history(window))


def test_scheduler_needs_consent_but_no_running_game_for_hoyolab(scheduler):
    s = scheduler
    s.tick()
    assert s.jobs == []
    s.manager.global_settings.gacha_history_targets = {"zzz": ACCOUNT}
    s.tick()
    s.tick()
    assert len(s.jobs) == 1
    s.jobs.pop()()
    assert len(s.writes) == 1
    assert s.writes[0]["uid"] == ACCOUNT["uid"]
    s.now.value += 1799
    s.tick()
    assert not s.jobs
    s.now.value += 1
    s.tick()
    assert len(s.jobs) == 1


@pytest.mark.parametrize("event", ["switch", "disabled", "deleted", "quitting", "restore"])
def test_late_response_cannot_write_after_owner_or_lifecycle_change(scheduler, hoyo, monkeypatch, event):
    s = scheduler
    s.manager.global_settings.gacha_history_targets = {"zzz": ACCOUNT}
    s.tick()
    assert len(s.jobs) == 1
    page = hoyo._client._request_zzz_record

    async def late_response(*args, **kwargs):
        response = await page(*args, **kwargs)
        if event == "switch":
            s.manager.global_settings.gacha_history_targets = {"zzz": {**ACCOUNT, "uid": str(UID + 1)}}
        elif event == "disabled":
            s.manager.global_settings.gacha_history_targets = {}
        elif event == "deleted":
            s.manager.managed_processes.clear()
        elif event == "quitting":
            s.window._shutting_down = True
            s.window._lifecycle_shutdown_event.set()
        else:
            s.window._beholder_restore_runtime_suspended = True
            s.window._lifecycle_shutdown_event.set()
        return response

    monkeypatch.setattr(hoyo._client, "_request_zzz_record", late_response)
    s.jobs.pop()()
    assert len(hoyo._client.calls) == 1
    assert not s.writes


def test_full_settings_client_omits_history_account(monkeypatch):
    import requests
    from src.api.client import ApiClient
    from src.data.data_models import GlobalSettings

    api = ApiClient.__new__(ApiClient)
    api.base_url = "http://testserver"
    api._pending_beholder_overrides = {}
    settings = GlobalSettings(gacha_history_targets={"zzz": ACCOUNT}, theme="dark")
    sent = []

    def put(session, method, url, *, json, headers, timeout):
        assert method == "PUT"
        sent.append(json)
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=settings.to_dict)

    monkeypatch.setattr(requests.Session, "request", put)
    assert api.save_global_settings(settings)
    assert sent[0]["theme"] == "dark"
    assert "gacha_history_targets" not in sent[0] and ACCOUNT["uid"] not in str(sent[0])
    assert api.global_settings.gacha_history_targets == {"zzz": ACCOUNT}


@pytest.mark.parametrize("case, requests_expected", [
    ("valid", 13), ("inactive", 0), ("uid", 0), ("server", 0), ("untrusted", 0),
    ("pid_reused", 1), ("wrong_response", 1), ("expired", 2),
])
def test_wuwa_explicit_input_needs_the_same_live_game_and_owner(
    client, monkeypatch, capsys, caplog, case, requests_expected,
):
    import requests
    from src.core import wuwa_history
    from src.data import database, models
    from tools import gacha_history_probe as probe

    register_games()
    target(client, WUWA)
    if case != "inactive":
        with database.SessionLocal.begin() as db:
            db.add(models.ProcessSession(id=1, process_id="wave", start_timestamp=100,
                                         session_status="open", session_owner="process_monitor",
                                         lease_token="fixture:wave:3:100.000000"))
    uid = "999" if case == "uid" else WUWA["uid"]
    server = wuwa_history._SERVERS["sea" if case == "server" else "asia"]
    page = "https://ignored.invalid/" if case == "untrusted" else wuwa_history._PAGE
    marker = "PRIVATE_SYNTHETIC_INPUT"
    link = (f"{page}svr_id={server}&player_id={uid}&lang=ko&gacha_id=2&gacha_type=3"
            f"&svr_area=global&record_id={marker}&resources_id=1&platform=PC")
    monkeypatch.setattr(sys, "stdin", io.StringIO(link + "\n"))
    calls, writes = [], []

    def local(path, payload=None):
        if payload is None:
            return client.get(path).json()
        writes.append(payload)
        return client.post(path, json=payload).json()

    def process(pid):
        assert pid == 3
        started = 101 if case == "pid_reused" and calls else 100
        return SimpleNamespace(is_running=lambda: True, create_time=lambda: started)

    def post(session, url, *, json, timeout, allow_redirects):
        pool = json["cardPoolType"]
        calls.append(pool)
        assert not session.trust_env and not allow_redirects
        assert url == wuwa_history._QUERY and marker not in url
        assert json["playerId"] == WUWA["uid"] and json["recordId"] == marker
        if case == "expired" and pool == 2:
            raise requests.ConnectionError(marker)
        rows = [] if pool != 1 else [
            {"resourceId": item, "name": f"품목{item}", "qualityLevel": 3,
             "cardPoolType": "공명자 이벤트", "time": "2026-01-01 12:00:00", "count": 1}
            for item in ITEMS
        ]
        if case == "wrong_response":
            rows[0]["playerId"] = "999"
        return SimpleNamespace(status_code=200, json=lambda: {"code": 0, "data": rows})

    monkeypatch.setattr(probe, "_post_history", local)
    monkeypatch.setattr(wuwa_history.psutil, "Process", process)
    monkeypatch.setattr(requests.Session, "post", post)
    assert probe.main(["--game", "wuwa", "--live"]) == (0 if case == "valid" else 2)
    assert calls == list(range(1, requests_expected + 1))
    assert len(writes) == (1 if case == "valid" else 0)
    rows = records(client, WUWA)
    assert [r["item_id"] for r in rows] == (list(map(str, ITEMS)) if case == "valid" else [])
    out, err = capsys.readouterr()
    assert marker not in out + err + caplog.text + str(writes) + str(rows)


# --- 명조 로그 링크 자동 수집 ---------------------------------------------------------

WUWA_TARGET = {"server": "asia", "uid": WUWA["uid"]}
WUWA_TOKEN = "fixture:wave:3:100.000000"


def wuwa_link(*, uid=WUWA["uid"], server="asia", record="PRIVATE_LOG_RECORD"):
    from src.core import wuwa_history

    return (f"{wuwa_history._PAGE}svr_id={wuwa_history._SERVERS[server]}&player_id={uid}&lang=ko"
            f"&gacha_id=2&gacha_type=3&svr_area=global&record_id={record}&resources_id=1&platform=PC")


def open_wuwa_session(session_id=1, token=WUWA_TOKEN, start=100, process_id="wave"):
    from src.data import database, models

    with database.SessionLocal.begin() as db:
        db.add(models.ProcessSession(id=session_id, process_id=process_id, start_timestamp=start,
                                     session_status="open", session_owner="process_monitor",
                                     lease_token=token))


def wuwa_rows(hour=12, items=ITEMS):
    return [
        {"resourceId": item, "name": f"품목{item}", "qualityLevel": 3,
         "cardPoolType": "공명자 이벤트", "time": f"2026-01-01 {hour:02}:00:00", "count": 1}
        for item in items
    ]


@pytest.fixture
def wuwa_auto(client, monkeypatch):
    """로그 링크·게임 프로세스·게임 서버만 합성으로 바꾸고 로컬 API는 격리 DB를 그대로 쓴다."""
    import requests
    from src.core import gacha_collection, wuwa_history, wuwa_log

    register_games()
    target(client, WUWA)
    state = SimpleNamespace(link=wuwa_link(), tokens=[], paths=[], calls=[], gets=[], posts=[], inserted=[],
                            started=100, pools={1: wuwa_rows()}, during=None)

    def local(path, payload=None):
        if payload is None:
            state.gets.append(path)
            return client.get(path).json()
        state.posts.append(payload)
        response = client.post(path, json=payload)
        if response.status_code != 200:
            raise ValueError
        state.inserted.append(response.json()["inserted"])
        return response.json()

    def latest(_self, paths, runtime_token):
        state.paths.append(tuple(paths))
        state.tokens.append(runtime_token)
        return state.link

    def process(pid):
        assert pid == 3
        return SimpleNamespace(is_running=lambda: True, create_time=lambda: state.started)

    def post(session, url, *, json, timeout, allow_redirects):
        assert url == wuwa_history._QUERY and not allow_redirects
        state.calls.append(json["cardPoolType"])
        if state.during and json["cardPoolType"] == 1:
            state.during()
        rows = state.pools.get(json["cardPoolType"], [])
        return SimpleNamespace(status_code=200, json=lambda: {"code": 0, "data": rows})

    monkeypatch.setattr(gacha_collection, "request_history", local)
    monkeypatch.setattr(wuwa_log.WuwaLogTail, "latest", latest)
    found = lambda path: (Path(path) / "Client.log",) if path == "C:/합성/명조" else ()
    for module in (wuwa_log, gacha_collection):
        monkeypatch.setattr(module, "find_log_files", found, raising=False)
    monkeypatch.setattr(wuwa_history.psutil, "Process", process)
    monkeypatch.setattr(requests.Session, "post", post)

    def run(is_current=lambda: True, game_paths=None):
        gacha_collection.collect_gacha_history(
            game="wuwa", **WUWA_TARGET, is_current=is_current, log_tail=wuwa_log.WuwaLogTail(),
            game_paths=game_paths or {"wave": (None, "C:/없음", "C:/합성/명조")},
        )

    state.run = run
    return state


def test_wuwa_log_link_is_collected_once_and_repeated_link_adds_nothing(client, wuwa_auto, caplog):
    s = wuwa_auto
    open_wuwa_session()
    s.run()
    assert s.tokens and set(s.tokens) == {WUWA_TOKEN}
    assert set(s.paths) == {(Path("C:/합성/명조") / "Client.log",)}
    assert s.calls == list(range(1, 14))
    assert len(s.posts) == 1
    assert {key: s.posts[0][key] for key in ("process_id", "session_id", "runtime_token")} == {
        "process_id": "wave", "session_id": 1, "runtime_token": WUWA_TOKEN,
    }
    rows = records(client, WUWA)
    assert [r["item_id"] for r in rows] == list(map(str, ITEMS))
    assert [r["group"] for r in rows] == list(range(10, 0, -1))
    assert all(r["is_sorted"] is True for r in rows)
    s.run()
    assert s.inserted == [10, 0]
    assert [r["item_id"] for r in records(client, WUWA)] == list(map(str, ITEMS))
    assert "PRIVATE_LOG_RECORD" not in caplog.text + str(records(client, WUWA))


@pytest.mark.parametrize("backup_first", [False, True])
def test_wuwa_pull_positions_match_backup_in_both_time_directions(dashboard, wuwa_auto, backup_first):
    open_wuwa_session()
    latest = wuwa_rows(13, [201]) + wuwa_rows() + wuwa_rows(11)
    wuwa_auto.pools = {1: latest[::-1], 2: latest}
    backup = pulls()
    for i, row in enumerate(backup["pulls"]):
        row.update(group=10 - i, isSorted=True)
    payload = {**WUWA, "data": backup}
    if backup_first:
        apply_preview(dashboard, payload, preview(dashboard, payload))
    wuwa_auto.run()
    assert wuwa_auto.inserted == [32 if backup_first else 42]
    replay = preview(dashboard, payload)
    assert replay["duplicates"] == 10 and replay["new"] == 0
    apply_preview(dashboard, payload, replay)
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    for pool in ("1", "2"):
        rows = [r for r in account["records"] if r["banner_type"] == pool]
        assert [r["item_id"] for r in rows] == list(map(str, [201] + ITEMS * 2))
        assert all(r["order_known"] is True for r in rows[1:])
    stored = records(dashboard, WUWA)
    assert all(r["is_sorted"] is True for r in stored)
    assert [r["group"] for r in stored if r["item_id"] == "201"] == [1, 1]


def test_wuwa_mixed_time_direction_keeps_uncertain_order(dashboard, wuwa_auto):
    open_wuwa_session()
    wuwa_auto.pools = {1: wuwa_rows(11, [301]) + wuwa_rows(13, [302]) + wuwa_rows()}
    wuwa_auto.run()
    rows = records(dashboard, WUWA)
    assert [r["item_id"] for r in rows] == list(map(str, [301, 302] + ITEMS))
    assert all(r["group"] is None and not r["is_sorted"] for r in rows)
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert all("order_known" not in r for r in account["records"])


def test_wuwa_partial_batch_does_not_commit_other_pools(client, wuwa_auto):
    open_wuwa_session()
    wuwa_auto.pools[2] = wuwa_rows()[:5]
    wuwa_auto.run()
    assert records(client, WUWA) == []


@pytest.mark.parametrize("pools", [{10, 11, 12}, {1, 10, 12}])
def test_wuwa_collects_banner_types_10_to_12_among_empty_types(client, wuwa_auto, pools):
    """10~12 유형에만 기록이 있거나 빈 유형이 섞여 있어도 1~13 전체를 조회해 모두 저장한다."""
    s = wuwa_auto
    s.pools = {pool: wuwa_rows() for pool in pools}
    open_wuwa_session()
    s.run()
    assert s.calls == list(range(1, 14))
    assert len(s.posts) == 1 and s.inserted == [len(ITEMS) * len(pools)]
    rows = records(client, WUWA)
    assert sorted({str(r["banner_type"]) for r in rows}) == sorted(map(str, pools))
    assert sorted(r["item_id"] for r in rows) == sorted(map(str, ITEMS * len(pools)))


@pytest.mark.parametrize("active", ["second", "first", "unregistered"])
def test_wuwa_collects_from_whichever_registered_process_is_running(client, wuwa_auto, active):
    """명조 등록이 둘이면 실행 중인 등록의 경로로만 찾고, 일정에 없는 실행은 조회하지 않는다."""
    from src.data import database, models

    s = wuwa_auto
    with database.SessionLocal.begin() as db:
        db.add(models.Process(id="wave2", name="합성2", user_preset_id="wuwa"))
    running = "wave" if active == "first" else "wave2"
    open_wuwa_session(token=f"fixture:{running}:3:100.000000", process_id=running)
    paths = {"wave": ("C:/합성/명조",), "wave2": ("C:/다른/명조",)}
    if active == "second":
        paths = {"wave": ("C:/다른/명조",), "wave2": (None, "C:/합성/명조")}
    elif active == "unregistered":
        paths = {"wave": paths["wave"]}
    s.run(game_paths=paths)
    if active == "unregistered":
        assert not s.posts and not s.calls and not s.paths
        assert records(client, WUWA) == []
        return
    assert set(s.paths) == {(Path("C:/합성/명조") / "Client.log",)}
    assert len(s.posts) == 1 and s.posts[0]["process_id"] == running
    assert [r["item_id"] for r in records(client, WUWA)] == list(map(str, ITEMS))


@pytest.mark.parametrize("case", [
    "no_link", "no_session", "two_sessions", "pid_reused", "target_released", "not_current",
    "other_uid", "other_server", "empty", "replaced_while_querying", "query_failure",
])
def test_wuwa_log_collection_writes_nothing_unless_same_run_and_owner(client, wuwa_auto, caplog, case):
    import requests
    from src.data import database, models

    s = wuwa_auto
    if case != "no_session":
        open_wuwa_session()
    is_current = lambda: True
    if case == "no_link":
        s.link = None
    elif case == "two_sessions":
        open_wuwa_session(2, "fixture:wave:4:150.000000", 150)
    elif case == "pid_reused":
        s.started = 101
    elif case == "target_released":
        target(client, {"game": "wuwa"})
    elif case == "not_current":
        is_current = lambda: False
    elif case == "other_uid":
        s.link = wuwa_link(uid="999")
    elif case == "other_server":
        s.link = wuwa_link(server="sea")
    elif case == "empty":
        s.pools.clear()
    elif case == "replaced_while_querying":
        def replace():
            with database.SessionLocal.begin() as db:
                previous = db.get(models.ProcessSession, 1)
                previous.end_timestamp, previous.session_status = 200, "closed"
            open_wuwa_session(2, "fixture:wave:3:300.000000", 300)
        s.during = replace
    elif case == "query_failure":
        def fail():
            raise requests.ConnectionError("PRIVATE_LOG_RECORD " + s.link)
        s.during = fail
    s.run(is_current)
    assert not s.posts
    assert records(client, WUWA) == []
    if case in ("no_link", "no_session", "two_sessions", "pid_reused", "target_released",
                "not_current", "other_uid", "other_server"):
        assert not s.calls
    assert "PRIVATE_LOG_RECORD" not in caplog.text
    assert "aki-gm-resources" not in caplog.text


@pytest.fixture
def both_games(scheduler):
    """두 게임이 함께 등록된 창에서 제출된 작업 키와 실행 순서를 기록한다."""
    from src.core.wuwa_log import WuwaLogTail

    s = scheduler
    s.manager.managed_processes.append(
        SimpleNamespace(id="wave", user_preset_id="wuwa", monitoring_path="C:/합성/Wuthering Waves.exe",
                        launch_path=None))
    s.manager.global_settings.gacha_history_targets = {"zzz": ACCOUNT, "wuwa": WUWA_TARGET}
    s.keys, s.pending = [], {}

    def submit(key, function, *args, **kwargs):
        s.keys.append(key)
        s.pending[key] = lambda: function(*args, **kwargs)
        return len(s.keys)

    s.window._submit_telemetry = submit
    s.window._api_backoff_until, s.window._api_backoff_failures = {}, {}
    s.window._wuwa_log_tail = WuwaLogTail()
    s.window._work_coordinator = SimpleNamespace(snapshot=lambda: SimpleNamespace(
        accepting=True, running_telemetry=tuple(sorted(s.pending)), pending_telemetry=(),
        running_lifecycle=(), pending_lifecycle={},
    ))
    return s


def finish(s, key):
    """제출된 작업의 완료를 알린다. 실제 조회 결과는 이 일정 검사의 대상이 아니다."""
    from src.gui import main_window
    from src.gui.work_coordinator import WorkResult

    s.pending.pop(key)
    result = WorkResult("telemetry", key, 1, None)
    main_window.MainWindow._on_background_work_result(s.window, result)


def test_wuwa_heartbeat_schedule_does_not_disturb_zzz(both_games, monkeypatch):
    from src.gui import main_window

    s = both_games
    s.tick()
    assert sorted(s.keys) == ["gacha_wuwa", "gacha_zzz"]
    s.tick()
    assert sorted(s.keys) == ["gacha_wuwa", "gacha_zzz"]
    finish(s, "gacha_wuwa")
    s.now.value += 60
    s.tick()
    assert s.keys.count("gacha_wuwa") == 2 and s.keys.count("gacha_zzz") == 1
    finish(s, "gacha_wuwa")
    s.now.value += 1740
    s.tick()
    assert s.keys.count("gacha_zzz") == 2 and s.keys.count("gacha_wuwa") == 3


@pytest.mark.parametrize("change", ["wuwa_released", "wuwa_unregistered"])
def test_wuwa_is_not_submitted_without_target_or_game_and_zzz_keeps_running(both_games, change):
    s = both_games
    if change == "wuwa_released":
        s.manager.global_settings.gacha_history_targets = {"zzz": ACCOUNT}
    else:
        s.manager.managed_processes[:] = [p for p in s.manager.managed_processes if p.id != "wave"]
    s.tick()
    s.tick()
    assert s.keys == ["gacha_zzz"]


def test_gfl2_requires_a_provider_and_preserves_other_schedules(both_games, monkeypatch):
    from src.core import gacha_collection

    s = both_games
    path = r"C:\fixture\gf2_exilium.exe"
    s.manager.managed_processes.append(SimpleNamespace(
        id="dolls", user_preset_id=None, monitoring_path=path, launch_path=None,
    ))
    owner = {"server": "haoplay-kr", "uid": "123456"}
    s.manager.global_settings.gacha_history_targets["gfl2"] = owner
    s.window._read_gfl2_history = None
    s.tick()
    assert sorted(s.keys) == ["gacha_wuwa", "gacha_zzz"]
    received = []
    active = dict(owner, game="gfl2", process_id="dolls", session_id=3, runtime_token="fixture-3")

    def read(selected, is_current):
        received.append((selected, is_current()))
        return dict(owner, pulls=[])

    monkeypatch.setattr(gacha_collection, "request_history", lambda path: active)
    s.window._read_gfl2_history = read
    s.tick()
    s.tick()
    assert sorted(s.keys) == ["gacha_gfl2", "gacha_wuwa", "gacha_zzz"]
    s.pending["gacha_gfl2"]()
    assert received == [(active, True)]
    finish(s, "gacha_gfl2")
    s.tick()
    assert s.keys.count("gacha_gfl2") == 2
    s.window._read_gfl2_history = None
    s.pending["gacha_gfl2"]()
    assert received == [(active, True)]
