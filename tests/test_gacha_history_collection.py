"""호스트의 자동 조회부터 저장·재조회까지 합성 게임 응답만 사용한다."""

from datetime import datetime, timezone
import io
import sys
from threading import Event
from types import SimpleNamespace

import genshin
import pytest

from src.services.hoyolab import HoYoLabService
from test_gacha_history import rng_backup, rng_signal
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


def test_cli_asks_before_setting_or_releasing_a_target(client, monkeypatch, capsys):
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
    enable = ["--game", "zzz", "--server", ACCOUNT["server"], "--enable-auto"]
    disable = ["--game", "zzz", "--disable-auto"]
    for options, answer, count in (
        (enable, "취소", 0), (enable, "활성화", 1), (disable, "유지", 1), (disable, "해제", 2),
    ):
        stdin = (ACCOUNT["uid"] + "\n" if options == enable else "") + answer + "\n"
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        assert probe.main(options) == 0
        assert writes == [PATH + "/target"] * count
        assert client.get(PATH + "/targets").json() == ({"zzz": ACCOUNT} if count == 1 else {})
        out, err = capsys.readouterr()
        assert ACCOUNT["uid"] not in out + err


@pytest.fixture
def scheduler(monkeypatch, hoyo):
    from src.core import gacha_collection
    from src.gui import main_window
    from src.services import hoyolab

    jobs, writes = [], []
    now = SimpleNamespace(value=1000.0)
    manager = SimpleNamespace(
        managed_processes=[SimpleNamespace(id="zen", user_preset_id="zenless_zone_zero")],
        global_settings=SimpleNamespace(gacha_history_targets={}),
    )

    def submit(key, function, **kwargs):
        jobs.append(lambda: function(**kwargs))
        return len(jobs)

    window = SimpleNamespace(
        _shutting_down=False, _beholder_restore_runtime_suspended=False,
        _lifecycle_shutdown_event=Event(), data_manager=manager,
        _gacha_schedule=None, _submit_telemetry=submit,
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

    def put(url, *, json, headers, timeout):
        sent.append(json)
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=settings.to_dict)

    monkeypatch.setattr(requests, "put", put)
    assert api.save_global_settings(settings)
    assert sent[0]["theme"] == "dark"
    assert "gacha_history_targets" not in sent[0] and ACCOUNT["uid"] not in str(sent[0])
    assert api.global_settings.gacha_history_targets == {"zzz": ACCOUNT}


@pytest.mark.parametrize("case, requests_expected", [
    ("valid", 8), ("inactive", 0), ("uid", 0), ("server", 0), ("untrusted", 0),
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
