"""호스트에 저장한 합성 기록으로 로컬 대시보드의 읽기 경계를 검증한다."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError

from test_gacha_history import rng_backup, rng_signal
from test_gacha_history_storage import ITEMS, PATH, WUWA, ZZZ, client, pulls, save, signals


DASHBOARD = "/api/dashboard/gacha-history"


@pytest.fixture
def dashboard(client):
    from src.api.dashboard import router

    client.app.include_router(router)
    return client


def test_saved_pulls_appear_once_in_acquisition_order(dashboard):
    save(dashboard, WUWA, pulls(), 10)
    save(dashboard, WUWA, pulls(), 0)
    save(dashboard, ZZZ, signals("9876543210123456789"), 1)
    # 나중에 저장한 과거 기록의 표기 시각은 더 크지만 실제 획득은 한 시간 전이다.
    older = pulls()
    older["pulls"] = [dict(older["pulls"][0], resourceId=999, group=1,
                           time="2026-01-01T13:00:00+10:00")]
    save(dashboard, WUWA, older, 1)

    response = dashboard.get(DASHBOARD)
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert "9876543210123456789" not in response.text
    accounts = response.json()["accounts"]
    assert sorted(a["game"] for a in accounts) == ["wuwa", "zzz"]
    assert all(WUWA["uid"] not in a["uid_masked"] for a in accounts)
    by_game = {a["game"]: a["records"] for a in accounts}
    assert [r["item_id"] for r in by_game["wuwa"]] == list(map(str, ITEMS)) + ["999"]
    # 명조 +08:00과 젠존제 원본 페이지의 region_time_zone=0은 모두 UTC+8이다.
    latest = datetime(2026, 1, 1, 4, tzinfo=timezone.utc).astimezone().isoformat()
    assert by_game["wuwa"][0]["time"] == latest
    assert by_game["zzz"] == [{
        "time": latest, "item_id": "007", "name": None, "rank": None,
        "banner_scheme": "game", "banner_type": "2", "banner_id": None,
    }]


def test_first_read_does_not_create_settings_or_write_history(dashboard):
    from src.data import database, models

    @event.listens_for(database.engine, "connect")
    def read_only(connection, _record):
        connection.execute("PRAGMA query_only=ON")

    assert dashboard.get(DASHBOARD).json() == {"accounts": []}
    with database.SessionLocal() as db:
        assert db.query(models.GlobalSettings).count() == 0


def test_account_switch_keeps_archives_separate_from_empty_targets(dashboard):
    old, new = ({**ZZZ, "uid": uid} for uid in ("11117777", "22227777"))
    save(dashboard, old, signals("51", owner=old), 1)
    assert dashboard.post(PATH + "/target", json=old).status_code == 200
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert account["collection_enabled"] and len(account["records"]) == 1

    assert dashboard.post(PATH + "/target", json=new).status_code == 200
    response = dashboard.get(DASHBOARD)
    assert all(o["uid"] not in response.text for o in (old, new))
    archive, target = sorted(response.json()["accounts"], key=lambda a: a["collection_enabled"])
    assert not archive["collection_enabled"] and len(archive["records"]) == 1
    assert target["collection_enabled"] and not target["records"]
    assert archive["uid_masked"] != target["uid_masked"]
    assert all("7777" in a["uid_masked"] for a in (archive, target))


def test_backup_codes_stay_separate_and_out_of_remote_summary(dashboard):
    from src.api.remote_routes import create_remote_router
    from src.data import database

    owner = {**ZZZ, "uid": "123"}
    save(dashboard, owner, rng_backup(rng_signal()), 1)
    save(dashboard, owner, signals("31", owner=owner), 1)
    save(dashboard, {**ZZZ, "game": "hsr"}, {"hkrpg": [{
        "server": "asia", "uid": ZZZ["uid"], "timezone": 8,
        "list": [{"id": "92", "gacha_type": "11", "gacha_id": "B02",
                  "item_id": "A05", "time": "2023-11-15 06:13:20"}],
    }]}, 1)
    accounts = dashboard.get(DASHBOARD).json()["accounts"]
    assert all(not a["collection_enabled"] for a in accounts)
    records = {a["game"]: a["records"] for a in accounts}
    assert [(r["banner_scheme"], r["banner_type"]) for r in records["zzz"]] == [
        ("game", "2"), ("rng.moe", "4500"),
    ]
    assert records["hsr"][0]["item_id"] == "A05"

    def get_db():
        with database.SessionLocal() as db:
            yield db

    dashboard.app.include_router(create_remote_router(get_db, auth_token="synthetic"))
    remote = dashboard.get("/remote/dashboard/summary", headers={"Authorization": "Bearer synthetic"})
    assert remote.status_code == 200
    assert set(remote.json()) == {"range", "metrics", "mobile_metrics"}
    assert all(value not in remote.text for value in ("gacha", "uid_masked", "A05"))


def test_database_error_hides_private_details(dashboard, monkeypatch):
    from src.data import crud

    def fail(_db):
        raise SQLAlchemyError("synthetic-private-error")

    monkeypatch.setattr(crud, "get_dashboard_gacha_history", fail)
    response = dashboard.get(DASHBOARD)
    assert response.status_code == 500
    assert "no-store" in response.headers["cache-control"]
    assert "synthetic-private-error" not in response.text
