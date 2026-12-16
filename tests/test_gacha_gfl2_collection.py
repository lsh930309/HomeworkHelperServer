"""합성 발주 결과만으로 소전2 감시 세션부터 전용 DB와 대시보드까지 확인한다."""
from datetime import datetime, timezone

import pytest

from test_dashboard_exilium import FIRST, ITEMS, OTHER, OWNER, STAMP, backup, row, site, sync
from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_history_collection import both_games, finish, hoyo, scheduler
from test_gacha_history_storage import PATH, WUWA, client, records


pytestmark = pytest.mark.usefixtures("resource_test_isolation")
ACTIVE = PATH + "/active/gfl2"
COLLECT = PATH + "/collect"
GAME = r"C:\fixture\GF2_Exilium.exe"
STAMP_UTC = datetime.fromtimestamp(STAMP, timezone.utc).isoformat()


def pull(item=10012, *, order=0, **fields):
    return {
        "poolType": 3, "poolId": 142001, "itemId": str(item), "name": None,
        "rarity": 5 if item == 1066 else 3, "time": STAMP_UTC, "raw_order": order, **fields,
    }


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
    assert all(r.get("pull_number") is None for r in stored)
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
    for invalid in (dict(data, uid=OTHER["uid"]), dict(data, server="other"), backup(row())):
        assert client.post(COLLECT, json=dict(active, data=invalid)).status_code == 422
    assert not records(client, OWNER)


@pytest.mark.parametrize("backup_first", [True, False])
def test_same_records_match_earlier_backup_in_either_direction(dashboard, active, site, backup_first):
    site.data = backup(*(row(item, pull_number=i) for i, item in enumerate(ITEMS, 1)))
    data = result(*(pull(item, order=i) for i, item in enumerate(reversed(ITEMS))))
    if backup_first:
        assert sync(dashboard)["changed"] == 10
    submit(dashboard, active, data, 0 if backup_first else 10)
    before = records(dashboard, OWNER)
    assert len(before) == 10 and sync(dashboard)["matched"] == 10
    assert records(dashboard, OWNER) == before
    if backup_first:
        assert [r["pull_number"] for r in before] == list(range(1, 11))


@pytest.mark.parametrize("backup_first", [True, False])
def test_unranked_overlap_preserves_source_and_appends_new_record(dashboard, active, site, backup_first):
    # 게임은 등급을 제공하지 않는다. 양쪽에 같은 열 건이 있고 나중에 합치는 쪽에만 새 발주가 있다.
    archive = [row(item, pull_number=i) for i, item in enumerate(ITEMS, 1)]
    direct = [pull(item, order=i, rarity=None) for i, item in enumerate(reversed(ITEMS))]
    extra = row(1066, type_id=6, pool_id=24001, wonStatus="win")
    site.data = backup(*archive)
    if backup_first:
        assert sync(dashboard)["changed"] == 10
    else:
        submit(dashboard, active, result(*direct), 10)
    before = records(dashboard, OWNER)
    assert [int(r["item_id"]) for r in before] == ITEMS
    assert before[-1]["rank"] == ("5" if backup_first else None)
    if backup_first:
        submit(dashboard, active, result(*direct, pull(1066, poolType=6, poolId=24001, rarity=None)), 1)
    else:
        site.data = backup(*archive, extra)
        update = sync(dashboard)
        assert (update["matched"], update["changed"]) == (10, 1)
    after = records(dashboard, OWNER)
    assert [r for r in after if r["banner_type"] == "3"] == before
    assert [r["item_id"] for r in after if r["banner_type"] == "6"] == ["1066"]
    assert records(dashboard, OTHER) == []
    assert sync(dashboard)["changed"] == 0
    assert records(dashboard, OWNER) == after


def test_backup_projects_only_explicit_compatible_top_results_on_personal_banners(dashboard, site):
    site.data = backup(
        row(1066, type_id=1, wonStatus="win"),
        row(1066, type_id=6, wonStatus="lose", isFirstGuarantee=False),
        row(10002, type_id=7, rarity=5, wonStatus="guarantee", isFirstGuarantee=True),
        row(1066, type_id=3, wonStatus="lose"),
        row(10002, type_id=4, rarity=5, wonStatus="win"),
        row(1038, type_id=6, rarity=4, wonStatus="win", time=STAMP + 1),
        row(1067, type_id=6, rarity=5, wonStatus="win", isFirstGuarantee=True, time=STAMP + 2),
        row(1068, type_id=6, rarity=5, wonStatus="lose", isFirstGuarantee=True, time=STAMP + 3),
        row(1069, type_id=6, rarity=5, isFirstGuarantee=False, time=STAMP + 4),
    )
    assert sync(dashboard, first=True)["changed"] == 9
    before = records(dashboard, OWNER)
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    shown = sorted((r["banner_type"], r["item_id"], r["wonStatus"])
                   for r in account["records"] if "wonStatus" in r)
    assert shown == [("1", "1066", "win"), ("6", "1066", "lose"), ("7", "10002", "guarantee")]
    assert all("isFirstGuarantee" not in r for r in account["records"])
    assert records(dashboard, OWNER) == before


def test_unknown_round_and_rarity_are_not_invented_for_export(dashboard, active, site):
    site.data = backup(FIRST)
    unknown = pull(1066, poolType=6, rarity=None)
    del unknown["poolId"]
    submit(dashboard, active, result(unknown), 1)
    record, = records(dashboard, OWNER)
    assert record["banner_id"] is None and record["rank"] is None
    sync(dashboard, "export", status=409)
    assert not site.writes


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
