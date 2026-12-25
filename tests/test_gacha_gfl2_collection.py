"""합성 발주 결과만으로 소전2 감시 세션부터 전용 DB와 대시보드까지 확인한다."""
from datetime import datetime, timezone

import pytest

from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_history_collection import both_games, finish, hoyo, scheduler
from test_gacha_history_storage import PATH, WUWA, client, records
from test_gfl2_history import auth, item as response_row, ok, server


pytestmark = pytest.mark.usefixtures("resource_test_isolation")
OWNER = dict(game="gfl2", server="haoplay-kr", uid="123456")
OTHER = dict(OWNER, uid="983456")
STAMP = 1733625317
ITEMS = [10012, 1038, 10012, 10012, 10013, 10011, 10014, 10012, 10012, 1066]
ACTIVE = PATH + "/active/gfl2"
COLLECT = PATH + "/collect"
GAME = r"C:\fixture\GF2_Exilium.exe"
STAMP_UTC = datetime.fromtimestamp(STAMP, timezone.utc).isoformat()


def pull(item=10012, *, order=0, **fields):
    return {
        "poolType": 3, "poolId": 142001, "itemId": str(item), "name": None,
        "rarity": 5 if item == 1066 else 3, "time": STAMP_UTC, "raw_order": order, **fields,
    }


def collected(item=10012, *, order=0, pool_id="142001", **fields):
    """실제 수집기가 내는 행이다. 이름과 등급은 비어 있고 회차 ID는 문자열이거나 None이다."""
    return pull(item, order=order, poolId=pool_id, rarity=None, **fields)


def legacy(*rows):
    """회차 ID를 넘기지 않던 예전 수집기의 행으로 바꾼다."""
    return [{key: value for key, value in row.items() if key != "poolId"} for row in rows]


def result(*rows):
    return {"server": OWNER["server"], "uid": OWNER["uid"], "pulls": list(rows)}


def register(*, number=1, preset=None, path=GAME):
    from src.data import database, models

    with database.SessionLocal.begin() as db:
        key = f"game-{number}"
        db.add(models.Process(id=key, name="합성", user_preset_id=preset, monitoring_path=path))
        db.flush()
        db.add(models.ProcessSession(
            id=number, process_id=key, session_owner="process_monitor", session_status="open",
            start_timestamp=100, lease_token=f"fixture-{number}",
        ))


def target(http, owner):
    response = http.post(PATH + "/target", json=owner)
    assert response.status_code == 200 and response.json()["enabled"] == ("uid" in owner)


@pytest.fixture
def active(client):
    register()
    target(client, OWNER)
    expected = dict(OWNER, process_id="game-1", session_id=1, runtime_token="fixture-1")
    assert client.get(ACTIVE).json() == expected
    return expected


def submit(http, active, data, inserted):
    response = http.post(COLLECT, json=dict(active, data=data))
    assert response.status_code == 200, response.text
    assert response.json()["inserted"] == inserted


def test_automatic_result_reaches_dashboard_and_only_new_records_are_appended(
    dashboard, active, both_games, monkeypatch,
):
    from src.core import gacha_collection
    from src.data import database, models

    data = result(*(pull(item, order=i) for i, item in enumerate(reversed(ITEMS))))
    data["pulls"].reverse()  # 배열 순서와 게임의 응답 순번을 분리한다.
    data["pulls"].append(pull(1066, poolType=6, poolId="24001", name="합성 인형"))
    received, inserted = [], []

    def local(path, payload=None):
        if payload is None:
            assert path == ACTIVE
            return dashboard.get(path).json()
        assert path == COLLECT
        response = dashboard.post(path, json=payload)
        response.raise_for_status()
        inserted.append(response.json()["inserted"])
        return response.json()

    def read(current, is_current):
        assert is_current()
        received.append(current)
        return data

    monkeypatch.setattr(gacha_collection, "request_history", local)
    s = both_games
    with database.SessionLocal() as db:
        s.manager.managed_processes = db.query(models.Process).all()
    s.manager.global_settings.gacha_history_targets = dashboard.get(PATH + "/targets").json()
    s.window._read_gfl2_history = read

    def tick():
        s.tick()
        assert list(s.pending) == ["gacha_gfl2"]
        s.pending["gacha_gfl2"]()
        finish(s, "gacha_gfl2")

    tick()
    tick()
    assert received == [active, active] and inserted == [11, 0]
    stored = [r for r in records(dashboard, OWNER) if r["banner_type"] == "3"]
    assert [int(r["item_id"]) for r in stored] == ITEMS
    assert [r["group"] for r in stored] == list(range(1, 11))
    response = dashboard.get(DASHBOARD)
    assert OWNER["uid"] not in response.text and active["runtime_token"] not in response.text
    account, = response.json()["accounts"]
    assert account["game"] == "gfl2" and account["collection_enabled"]
    ten = [r for r in account["records"] if r["banner_type"] == "3"]
    assert [int(r["item_id"]) for r in ten] == ITEMS[::-1]
    assert all(r["order_known"] and r["rank"] == str(5 if r["item_id"] == "1066" else 3) for r in ten)
    other, = [r for r in account["records"] if r["banner_type"] == "6"]
    assert other["banner_id"] == "24001" and other["name"] == "합성 인형"

    # 뒤늦게 반영된 과거 기록만 한 건 늘어난다.
    data["pulls"].append(pull(order=10, time="2024-01-01T05:00:00+09:00"))
    tick()
    assert inserted == [11, 0, 1]
    target(dashboard, {"game": "gfl2"})
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert not account["collection_enabled"] and len(account["records"]) == 12


def test_collect_requires_one_registered_execution_and_explicit_consent(client):
    register(number=1, path=r"C:\fixture\not_gf2_exilium.exe")
    register(number=2, preset="wuwa")
    target(client, WUWA)
    assert client.get(ACTIVE).json() == {}
    target(client, OWNER)
    assert client.get(ACTIVE).json() == {}
    register(number=3, preset="gfl2", path=None)
    current = client.get(ACTIVE).json()
    assert current["process_id"] == "game-3"
    register(number=4)
    assert client.get(ACTIVE).json() == {}
    assert client.post(COLLECT, json=dict(current, data=result(pull()))).status_code == 409
    assert client.get(PATH + "/active/wuwa").json()["process_id"] == "game-2"
    assert not records(client, OWNER)


@pytest.mark.parametrize("event", ["switch", "disable", "closed", "restart", "wrong_process"])
def test_commit_rechecks_owner_and_session(client, active, event):
    from src.data import database, models

    submit(client, active, result(pull()), 1)
    before = records(client, OWNER)
    if event in ("switch", "disable"):
        target(client, OTHER if event == "switch" else {"game": "gfl2"})
    elif event == "wrong_process":
        active["process_id"] = "another"
    else:
        with database.SessionLocal.begin() as db:
            session = db.get(models.ProcessSession, 1)
            if event == "closed":
                session.end_timestamp = 400
            else:
                session.lease_token = "restarted"
    data = result(pull(poolType=7))
    assert client.post(COLLECT, json=dict(active, data=data)).status_code == 409
    assert records(client, OWNER) == before and records(client, OTHER) == []


@pytest.mark.parametrize("earliest_first", [True, False])
def test_time_direction_uses_instants_not_string_order(client, active, earliest_first):
    older = "2025-12-31T20:00:00+00:00"
    newer = "2026-01-01T04:00:00+07:00"
    equivalent = "2025-12-31T21:00:00Z"
    rows = [pull(1, time=older), pull(2, time=newer), pull(3, time=equivalent)]
    if not earliest_first:
        rows.reverse()
    submit(client, active, result(*(dict(r, raw_order=i) for i, r in enumerate(rows))), 3)
    batch = [r for r in records(client, OWNER) if r["item_id"] != "1"]
    assert [(r["item_id"], r["group"]) for r in batch] == [("2", 1), ("3", 2)]


@pytest.mark.parametrize("change", [
    {"raw_order": 0}, {"raw_order": 2}, {"raw_order": True}, {"itemId": "7x"},
    {"poolId": 0}, {"rarity": 2}, {"poolType": True}, {"time": "2025-01-01T00:00:00"},
])
def test_malformed_order_or_record_rejects_all_types(client, active, change):
    data = result(pull(poolType=6), pull(), dict(pull(order=1), **change))
    response = client.post(COLLECT, json=dict(active, data=data))
    assert response.status_code == 422
    assert not records(client, OWNER)


def test_non_monotonic_response_cannot_be_silently_reordered(client, active):
    data = result(pull(), pull(order=1, time="2025-01-01T12:00:00+09:00"),
                  pull(order=2, time="2024-01-01T12:00:00+09:00"))
    assert client.post(COLLECT, json=dict(active, data=data)).status_code == 422
    assert not records(client, OWNER)


def test_payload_cannot_bypass_owner_or_collection_boundary(client, active):
    data = result(pull())
    for path in (PATH, PATH + "/preview"):
        assert client.post(path, json=dict(OWNER, data=data)).status_code == 422
    for invalid in (dict(data, uid=OTHER["uid"]), dict(data, server="other"), dict(data, state={})):
        assert client.post(COLLECT, json=dict(active, data=invalid)).status_code == 422
    assert not records(client, OWNER)


def test_history_is_only_collected_never_imported_or_synced(client, active):
    # 소녀전선2는 호스트 수집만 받는다. 사이트 백업 형식과 수집 형식 모두 저장·미리보기·가져오기로는 들어오지 않는다.
    site_backup = {"version": 1, "state": {"profilesData": {"first": {"pulls": {"3": [{
        "uid": OWNER["uid"], "server": OWNER["server"], "type_id": 3, "pool_id": 142001,
        "item": 10012, "time": STAMP, "rarity": 3,
    }]}}}}}
    for data in (site_backup, result(collected())):
        for path, extra in ((PATH, {}), (PATH + "/preview", {}), (PATH + "/import", {"expected": {}})):
            assert client.post(path, json=dict(OWNER, data=data, **extra)).status_code == 422
    for action in ("connect", "sync"):
        response = client.post(f"{PATH}/exilium/{action}", json={}, headers={"Origin": "http://testserver"})
        assert response.status_code == 404
    assert not records(client, OWNER)


def stored_rows():
    """내부 ID·묶음 키·순번까지 포함한 저장 행 전체. 채우기가 다른 열을 건드리지 않는지 볼 때 쓴다."""
    from src.data import database, models

    with database.SessionLocal() as db:
        rows = db.query(models.GachaHistory).order_by(models.GachaHistory.id)
        return [(r.id, r.uid, r.source_key, r.position, dict(r.record)) for r in rows]


def without_round(rows):
    return [(*row[:4], {k: v for k, v in row[4].items() if k != "banner_id"}) for row in rows]


def test_collector_output_keeps_the_round_id_until_the_dashboard(dashboard, active, server, monkeypatch):
    # 가짜 수집 행이 아니라 실제 수집기가 게임 서버 응답에서 만든 결과를 그대로 저장 경로에 넣는다.
    from src.core import gfl2_history
    from src.core.gacha_history import GFL2_PULL_FIELDS

    monkeypatch.setattr(gfl2_history, "_INTERVAL", 0)
    server.pages = {
        3: [ok([dict(response_row(1066, STAMP), pool_id=142001), dict(response_row(10012, STAMP), pool_id=142001)])],
        1: [ok([dict(response_row(10013, STAMP), pool_id=0)])],
    }
    data = gfl2_history.read_gfl2_history(auth(), OWNER, lambda: True)
    assert all(row.keys() == GFL2_PULL_FIELDS for row in data["pulls"])
    assert [row["poolId"] for row in data["pulls"]] == [None, "142001", "142001"]
    submit(dashboard, active, data, 3)
    submit(dashboard, active, data, 0)
    assert {r["banner_type"]: r["banner_id"] for r in records(dashboard, OWNER)} == {"1": None, "3": "142001"}
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert sorted((r["banner_type"], r["banner_id"]) for r in account["records"]) == [
        ("1", None), ("3", "142001"), ("3", "142001")]
    assert all(r.keys() <= {"time", "banner_scheme", "banner_type", "banner_id", "item_id", "name", "rank",
                            "order_known"} for r in account["records"])


def test_empty_round_id_of_stored_records_is_filled_from_the_next_collection(client, active):
    # 예전 수집기가 회차 ID 없이 저장한 10연차와 선택 발주 한 건이 있다.
    ten = [collected(item, order=i) for i, item in enumerate(reversed(ITEMS))]
    custom = collected(1066, poolType=6, pool_id="61002")
    submit(client, active, result(*legacy(*ten, custom)), 11)
    before = stored_rows()
    assert all(row[4]["banner_id"] is None and row[4]["rank"] is None for row in before)

    # 같은 기록을 회차 ID와 함께 다시 읽으면 새 행은 없고 빈 회차 ID만 채워진다. 새로 뽑은 한 건은 추가된다.
    newer = collected(10011, time=datetime.fromtimestamp(STAMP + 60, timezone.utc).isoformat())
    data = result(newer, *(dict(row, raw_order=row["raw_order"] + 1) for row in ten), custom)
    submit(client, active, data, 1)
    after = stored_rows()
    assert without_round(after[:11]) == without_round(before)
    assert [row[4]["banner_id"] for row in after] == ["142001"] * 10 + ["61002", "142001"]

    # 반복 수집과 예전 형태의 재제출 모두 저장분을 바꾸지 않는다. 채운 값은 지워지지 않는다.
    submit(client, active, data, 0)
    submit(client, active, result(*legacy(*ten, custom)), 0)
    assert stored_rows() == after


def test_only_empty_rows_of_a_batch_are_filled_and_other_accounts_are_untouched(client, active):
    mixed = [collected(101), *legacy(collected(102, order=1)), collected(103, order=2, pool_id=None)]
    submit(client, active, result(*mixed), 3)
    target(client, OTHER)
    other = dict(active, uid=OTHER["uid"])
    submit(client, other, dict(result(*legacy(collected(101))), uid=OTHER["uid"]), 1)
    target(client, OWNER)
    before = stored_rows()

    filled = [collected(101), collected(102, order=1), collected(103, order=2)]
    submit(client, active, result(*filled), 0)
    after = stored_rows()
    assert without_round(after) == without_round(before)
    assert [(row[1], row[4]["banner_id"]) for row in after] == [
        (OWNER["uid"], "142001")] * 3 + [(OTHER["uid"], None)]


def test_different_round_id_blocks_fills_and_additions_of_the_same_request(client, active):
    first = collected(101, time=datetime.fromtimestamp(STAMP - 60, timezone.utc).isoformat())
    submit(client, active, result(*legacy(first), collected(102, order=1)), 2)
    before = stored_rows()
    data = result(collected(103, poolType=4, pool_id="24001"), first, collected(102, order=1, pool_id="142002"))
    assert client.post(COLLECT, json=dict(active, data=data)).status_code == 409
    assert stored_rows() == before


@pytest.mark.parametrize("conflict", ["order", "size", "round", "item", "rank"])
def test_conflicting_batch_blocks_other_new_types(client, active, conflict):
    batch = [pull(101, rarity=3 if conflict == "rank" else None), pull(102, order=1)]
    submit(client, active, result(*batch), 2)
    before = records(client, OWNER)
    if conflict == "order":
        batch[0]["raw_order"], batch[1]["raw_order"] = 1, 0
    elif conflict == "size":
        batch.pop()
    elif conflict == "round":
        batch[0]["poolId"] += 1
    elif conflict == "item":
        batch[0]["itemId"] = "103"
    else:
        batch[0]["rarity"] = 4
    data = result(pull(poolType=4), *batch)
    assert client.post(COLLECT, json=dict(active, data=data)).status_code == 409
    assert records(client, OWNER) == before


@pytest.mark.parametrize("event", [
    "error", "cancel", "switch", "not_registered", "no_result", "unexpected_field", "wrong_uid",
])
def test_no_save_request_for_stale_or_incomplete_work(client, active, monkeypatch, caplog, event):
    from src.core import gacha_collection

    current = True
    seen, sent = [], []

    def local(path, payload=None):
        if payload is None:
            return client.get(path).json()
        sent.append(payload)

    def read(selected, is_current):
        nonlocal current
        seen.append(selected)
        if event == "error":
            raise ValueError("PRIVATE_SYNTHETIC_ERROR")
        if event == "switch":
            target(client, OTHER)
        if event == "cancel":
            current = False
        if event == "unexpected_field":
            return result(pull(extra="PRIVATE_SYNTHETIC_ERROR"))
        if event == "wrong_uid":
            return dict(result(pull()), uid=OTHER["uid"])
        return result() if event == "no_result" else result(pull())

    monkeypatch.setattr(gacha_collection, "request_history", local)
    key = "old" if event == "not_registered" else "game-1"
    gacha_collection.collect_gacha_history(
        **OWNER, game_paths={key: (GAME,)}, is_current=lambda: current, read_gfl2_history=read,
    )
    assert seen == ([] if event == "not_registered" else [active])
    assert not sent and not records(client, OWNER)
    assert "PRIVATE_SYNTHETIC_ERROR" not in caplog.text and OWNER["uid"] not in caplog.text
