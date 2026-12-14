"""격리된 호스트 DB에서 합성 이력의 저장·재조회·복원을 확인한다."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool


PATH = "/api/gacha-history"
WUWA = {"game": "wuwa", "server": "asia", "uid": "001"}
ZZZ = {"game": "zzz", "server": "asia", "uid": "001"}
ITEMS = [101, 102, 103, 104, 105, 106, 107, 104, 108, 104]


def pulls():
    return {
        "playerId": WUWA["uid"], "server": "asia",
        "pulls": [
            {"resourceId": item, "name": f"품목{item}", "cardPoolType": 1,
             "qualityLevel": 3, "time": "2026-01-01T12:00:00+08:00",
             "group": 9 - i, "isSorted": False}
            for i, item in enumerate(ITEMS)
        ],
    }


def signals(*ids, owner=ZZZ):
    return {
        "server": owner["server"], "region_time_zone": 0,
        "list": [
            {"id": record_id, "uid": owner["uid"], "gacha_type": "2",
             "item_id": "007", "time": "2026-01-01 12:00:00"}
            for record_id in ids
        ],
    }


@pytest.fixture
def client(resource_test_isolation, monkeypatch, tmp_path):
    from src.api import beholder_routes
    from src.api.gacha_history_routes import create_gacha_history_router
    from src.data import database
    from src.data.database_coordination import create_database_coordinator

    directory = tmp_path / "homework_helper_data"
    directory.mkdir()
    path = directory / "app_data.db"
    engine = create_engine(f"sqlite:///{path}", poolclass=NullPool)
    event.listen(engine, "connect", database.set_sqlite_pragma)
    sessions = sessionmaker(bind=engine, autoflush=False)
    coordinator = create_database_coordinator(directory)
    for module in (database, beholder_routes):
        monkeypatch.setattr(module, "base_dir", str(tmp_path))
        monkeypatch.setattr(module, "data_dir", str(directory))
        monkeypatch.setattr(module, "db_path", str(path))
        monkeypatch.setattr(module, "engine", engine)
        monkeypatch.setattr(module, "SessionLocal", sessions)
    monkeypatch.setattr(beholder_routes, "database_coordinator", coordinator)

    def get_db():
        with coordinator.acquire_request(PATH), sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(create_gacha_history_router(get_db))
    app.include_router(beholder_routes.router)
    try:
        assert database.prepare_database_startup(coordinator)
        with TestClient(app) as http:
            yield http
    finally:
        engine.dispose()


def records(client, owner):
    result = client.get(PATH, params=owner)
    assert result.status_code == 200
    body = result.json()
    assert {key: body[key] for key in owner} == owner
    return body["records"]


def save(client, owner, data, inserted):
    result = client.post(PATH, json={**owner, "data": data})
    assert result.status_code == 200, result.text
    assert result.json()["inserted"] == inserted


def test_first_save_and_read(client):
    ids = ["0000000000000000003", "9876543210123456789"]
    assert records(client, WUWA) == records(client, ZZZ) == []
    save(client, WUWA, pulls(), 10)
    save(client, ZZZ, signals(*ids), 2)
    rows = records(client, WUWA)
    assert [row["item_id"] for row in rows] == list(map(str, ITEMS))
    assert [row["group"] for row in rows] == list(reversed(range(10)))
    assert all(row["is_sorted"] is False and row["offset_minutes"] == 480 for row in rows)
    assert [row["record_id"] for row in records(client, ZZZ)] == ids


@pytest.mark.parametrize("first_group", [10, None])
def test_replay_preserves_multiplicity_and_rejects_conflicting_order(client, first_group):
    data = pulls()
    for index, row in enumerate(data["pulls"]):
        if first_group is None:
            del row["group"]
        else:
            row["group"] = first_group - index
    save(client, WUWA, data, 10)
    original = records(client, WUWA)
    save(client, WUWA, data, 0)
    assert [row["item_id"] for row in original].count("104") == 3
    for row in data["pulls"]:
        row["time"] = "2026-01-01T04:00:00Z"
    # 같은 순간을 다른 시차로 입력해도 두 묶음으로 저장해서는 안 된다.
    save(client, WUWA, data, 0)
    assert records(client, WUWA) == original
    data["pulls"].reverse()
    assert client.post(PATH, json={**WUWA, "data": data}).status_code == 409
    assert records(client, WUWA) == original


def test_single_wuwa_pull_rejects_a_partial_group_before_saving_a_single(client):
    data = pulls()
    data["pulls"] = data["pulls"][:1]
    assert data["pulls"][0]["group"] == 9
    assert client.post(PATH, json={**WUWA, "data": data}).status_code == 422
    assert records(client, WUWA) == []
    data["pulls"][0]["group"] = 1
    save(client, WUWA, data, 1)
    save(client, WUWA, data, 0)
    row, = records(client, WUWA)
    assert row["item_id"] == "101" and row["group"] == 1


def test_same_record_id_is_scoped_to_account_and_server(client):
    owners = [ZZZ, {**ZZZ, "uid": "1"}, {**ZZZ, "server": "eu"}]
    for owner in owners:
        assert records(client, owner) == []
        save(client, owner, signals("31", owner=owner), 1)
        save(client, owner, signals("31", owner=owner), 0)
    save(client, ZZZ, signals("32", "31"), 1)
    assert sorted(r["record_id"] for r in records(client, ZZZ)) == ["31", "32"]
    for owner in owners[1:]:
        assert [r["record_id"] for r in records(client, owner)] == ["31"]


def test_conflict_aborts_entire_batch(client):
    save(client, ZZZ, signals("21"), 1)
    original = records(client, ZZZ)
    data = signals("22", "21")
    data["list"][1]["item_id"] = "008"
    assert client.post(PATH, json={**ZZZ, "data": data}).status_code == 409
    assert records(client, ZZZ) == original


@pytest.mark.parametrize("case", ["server", "uid", "timezone", "item", "partial"])
def test_ambiguous_input_does_not_write(client, case):
    data = pulls()
    if case == "server":
        del data["server"]
        data["server_verified"] = True
    elif case == "uid":
        data["playerId"] = "1"
    elif case == "timezone":
        for row in data["pulls"]:
            row["time"] = "2026-01-01T12:00:00"
    elif case == "item":
        data["pulls"][-1]["resourceId"] = 0
    else:
        data["pulls"] = data["pulls"][:5]
    response = client.post(PATH, json={**WUWA, "data": data})
    assert response.status_code == 422
    assert "품목101" not in response.text
    assert records(client, WUWA) == []


def test_uigf_profile_preserves_language_and_string_ids(client):
    data = {"nap": [{
        "uid": ZZZ["uid"], "server": "asia", "timezone": 8, "lang": "ko-kr",
        "list": [{"id": "0009", "item_id": "A05", "gacha_type": "3",
                  "gacha_id": "B02", "time": "2026-01-01 12:00:00"}],
    }]}
    save(client, ZZZ, data, 1)
    row, = records(client, ZZZ)
    assert (row["lang"], row["record_id"], row["item_id"], row["banner_id"]) == (
        "ko-kr", "0009", "A05", "B02"
    )


def test_rng_backup_preserves_record_metadata_on_replay(client):
    owner = {**ZZZ, "uid": "123"}
    item = {
        "uid": "0000000000000000017", "id": 101, "timestamp": 1700000000123,
        "gachaType": 4500, "gacha": 52, "rarity": 4, "manual": True, "no": 7,
    }
    store = {"region": "asia", "items": {"4500": [item]}}
    profile = {"bindUid": 123, "stores": {"1": store}}
    data = {"game": "zzz", "version": 1, "data": {"profiles": {"9": profile}}}
    save(client, owner, data, 1)
    row, = records(client, owner)
    assert row["timestamp_ms"] == item["timestamp"]
    assert row["record_id"] == item["uid"]
    assert row["manual"] is True and row["no"] == 7
    save(client, owner, data, 0)
    assert records(client, owner) == [row]


def test_api_client_uses_local_routes_and_does_not_print_errors(client, monkeypatch, capsys, caplog):
    import requests
    from src.api.client import ApiClient

    api = ApiClient.__new__(ApiClient)
    api.base_url = str(client.base_url).rstrip("/")
    monkeypatch.setattr(requests, "get", lambda url, params, timeout: client.get(url, params=params))
    monkeypatch.setattr(requests, "post", lambda url, json, timeout: client.post(url, json=json))
    assert api.save_gacha_history(**ZZZ, data=signals("11")) == {"inserted": 1}
    assert api.get_gacha_history(**ZZZ)["records"][0]["record_id"] == "11"

    def fail(*args, **kwargs):
        raise requests.ConnectionError("uid=synthetic-private-id")

    monkeypatch.setattr(requests, "get", fail)
    assert api.get_gacha_history(**{**ZZZ, "uid": "synthetic-private-id"}) is None
    out, err = capsys.readouterr()
    assert "synthetic-private-id" not in out + err + caplog.text


def seed_existing_data():
    from src.data import database, models

    with database.SessionLocal.begin() as db:
        db.add(models.GlobalSettings(id=1, theme="dark"))
        db.add(models.ProcessSession(process_id="game", start_timestamp=11, end_timestamp=31,
                                     session_duration=20))


def assert_existing_data():
    from src.data import database, models

    with database.SessionLocal() as db:
        assert db.query(models.GlobalSettings).one().theme == "dark"
        session = db.query(models.ProcessSession).one()
        assert (session.process_id, session.start_timestamp, session.end_timestamp,
                session.session_duration) == ("game", 11, 31, 20)


def test_mid_batch_failure_rolls_back_then_retry_succeeds(client):
    from src.data import database

    seed_existing_data()
    save(client, ZZZ, signals("11"), 1)
    with database.engine.begin() as connection:
        connection.execute(text("""
            CREATE TRIGGER fail_second BEFORE INSERT ON gacha_history
            WHEN (SELECT COUNT(*) FROM gacha_history) = 2
            BEGIN SELECT RAISE(ABORT, 'private-sql-failure'); END
        """))
    response = client.post(PATH, json={**ZZZ, "data": signals("12", "13")})
    assert response.status_code == 500
    assert "private-sql-failure" not in response.text
    assert [r["record_id"] for r in records(client, ZZZ)] == ["11"]
    assert_existing_data()
    with database.engine.begin() as connection:
        connection.execute(text("DROP TRIGGER fail_second"))
    save(client, ZZZ, signals("12", "13"), 2)
    assert [r["record_id"] for r in records(client, ZZZ)] == ["11", "12", "13"]
    assert_existing_data()


def test_upgrade_restart_and_restore_both_backup_generations(client):
    from src.api import beholder_routes
    from src.data import database, models

    seed_existing_data()
    # 테스트 전용 DB에서 이력 테이블이 없는 구판을 재현한다.
    models.GachaHistory.__table__.drop(database.engine)
    coordinator = beholder_routes.database_coordinator
    assert database.prepare_database_startup(coordinator)
    assert records(client, WUWA) == []
    assert_existing_data()
    save(client, WUWA, pulls(), 10)
    save(client, ZZZ, signals("11"), 1)
    database.engine.dispose()
    assert database.prepare_database_startup(coordinator)
    assert [row["item_id"] for row in records(client, WUWA)] == list(map(str, ITEMS))
    assert_existing_data()
    save(client, ZZZ, signals("12"), 1)

    for slot, count in ((1, 11), (2, 0)):
        preview = client.post("/api/beholder/backups/restore-preview", json={"slot": slot})
        assert preview.status_code == 200
        summary = preview.json()["backup"]["summary"]
        assert summary["table_counts"]["gacha_history"] == count
        assert f"가챠 기록 {count}건" in summary["user_summary"]
        restored = client.post("/api/beholder/backups/restore", json={"slot": slot})
        assert restored.status_code == 200 and restored.json()["ok"]
        assert [r["record_id"] for r in records(client, ZZZ)] == (["11"] if count else [])
        assert len(records(client, WUWA)) == (10 if count else 0)
        assert_existing_data()
