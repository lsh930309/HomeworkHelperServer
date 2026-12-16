"""호스트에 저장한 합성 기록으로 로컬 대시보드의 읽기 경계를 검증한다."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError

from test_gacha_history import rng_backup, rng_signal
from test_gacha_history_storage import ITEMS, PATH, WUWA, ZZZ, client, pulls, records, save, signals


DASHBOARD = "/api/dashboard/gacha-history"


@pytest.fixture
def dashboard(client, monkeypatch):
    from src.api import gacha_history_routes
    from src.api.dashboard import router

    # 이력 화면의 격리 검사는 인증서 파일과 OS 신뢰 저장소에 접근하지 않는다.
    monkeypatch.setattr(gacha_history_routes, "gfl2_capture_trusted", lambda: False)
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


def test_wuwa_orders_only_proven_ten_pull_without_changing_archive(dashboard):
    data = pulls()
    for i, row in enumerate(data["pulls"], 1):
        row.update(group=i, isSorted=True)
    # 같은 시각, 다른 유형의 순번이 불완전해도 첫 배너의 순서는 판정할 수 있다.
    other = [dict(r, cardPoolType=2) for r in data["pulls"]]
    other[0]["group"] = 2
    data["pulls"].extend(other)
    save(dashboard, WUWA, data, 20)
    original = records(dashboard, WUWA)
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    known = [r for r in account["records"] if r["banner_type"] == "1"]
    unknown = [r for r in account["records"] if r["banner_type"] == "2"]
    assert [r["item_id"] for r in known] == list(map(str, reversed(ITEMS)))
    assert all(r["order_known"] is True for r in known)
    assert [r["item_id"] for r in unknown] == list(map(str, ITEMS))
    assert all("order_known" not in r for r in unknown)
    assert records(dashboard, WUWA) == original


def test_hoyo_orders_ties_by_numeric_id_without_returning_ids(dashboard):
    ids = ["99999999999999999", "100000000000000001", "100000000000000000"]
    data = signals(*ids)
    for row, item in zip(data["list"], ["7", "9", "8"]):
        row["item_id"] = item
    save(dashboard, ZZZ, data, 3)
    response = dashboard.get(DASHBOARD)
    assert all(record_id not in response.text for record_id in ids)
    account, = response.json()["accounts"]
    assert [r["item_id"] for r in account["records"]] == ["9", "8", "7"]
    assert all(r["order_known"] is True for r in account["records"])


@pytest.mark.parametrize(("second_id", "manual"), [("009", False), ("10", True), ("0", False)])
def test_hoyo_unreliable_ties_are_not_proof_of_order(dashboard, second_id, manual):
    data = rng_backup(rng_signal(uid="9"), rng_signal(uid=second_id, manual=manual))
    save(dashboard, {**ZZZ, "uid": "123"}, data, 2)
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert len(account["records"]) == 2
    assert all("order_known" not in r for r in account["records"])


def test_first_read_does_not_create_settings_or_write_history(dashboard):
    from src.data import database, models

    @event.listens_for(database.gacha_engine, "connect")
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


def test_cross_origin_page_cannot_change_collection_target(dashboard):
    for headers in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        response = dashboard.post(PATH + "/target", json=ZZZ, headers=headers)
        assert response.status_code == 403
        assert dashboard.get(DASHBOARD).json() == {"accounts": []}


def test_dashboard_and_local_cli_can_change_collection_target(dashboard):
    # 대시보드는 같은 출처 Origin을 붙이고, 로컬 CLI(tools/gacha_history_probe.py)는 Origin 없이 호출한다.
    assert dashboard.post(PATH + "/target", json=ZZZ, headers={"Origin": "http://testserver"}).status_code == 200
    assert dashboard.post(PATH + "/target", json={"game": ZZZ["game"]}).status_code == 200
    assert dashboard.post(PATH + "/target", json=ZZZ).status_code == 200
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert account["collection_enabled"]
