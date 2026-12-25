"""소녀전선2 회차 ID(pool_id)의 수집·보완 계약을 실제 응답 형태와 실제 저장 형태로 확인한다.

게임 서버 응답 {code, data:{list:[{pool_id,item,time}], next}} → read_gfl2_history →
gacha_collection.collect_gacha_history → POST /api/gacha-history/collect → gacha_history.db →
GET /api/dashboard/gacha-history 를 그대로 지난다. 게임 서버 전송과 호스트 루프백 전송만 가짜로 바꾼다.

예전 저장분은 수집기가 pool_id를 버리던 시기의 행을 DB에 직접 넣어 재현한다. 그 형태가 당시 수집기
출력을 저장한 결과와 같다는 것은 test_legacy_rows_match_what_the_old_collector_output_stored 가 고정한다.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest
import requests


pytestmark = pytest.mark.usefixtures("resource_test_isolation")

PATH = "/api/gacha-history"
DASHBOARD = "/api/dashboard/gacha-history"
GAME = r"C:\fixture\GF2_Exilium.exe"
RECORD_URL = "https://gf2-gacha-record-kr.haoplay.com/list?game_channel_id=5"
TOKEN = "SYNTHETIC_GFL2_TOKEN"
AUTH = json.dumps({"url": RECORD_URL, "token": TOKEN})
OWNER = {"game": "gfl2", "server": "haoplay-kr", "uid": "123456"}
OTHER = {**OWNER, "uid": "983456"}
# 수집기가 순서대로 읽는 발주 유형. 저장 순서가 이 순서와 시각으로 정해진다.
POOLS = (1, 2, 3, 4, 5, 6, 7, 9, 10)
PAGE = 20
T0 = 1_750_000_000
TEN = [10012, 1038, 10012, 10012, 10013, 10011, 10014, 10012, 10012, 1066]


def instant(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def ten(pool_id, at, items=TEN):
    """10연차 한 번. 게임 서버는 같은 시각의 열 건을 최신순으로 돌려준다."""
    return [{"pool_id": pool_id, "item": item, "time": at} for item in items]


def one(pool_id, at, item):
    return [{"pool_id": pool_id, "item": item, "time": at}]


def history():
    """유형 3의 10연차, 유형 6의 두 회차(10연차 뒤 단발), 유형 7의 단발. 유형 3과 7은 같은 시각이다."""
    return {
        3: ten(142001, T0),
        6: one(24002, T0 + 7200, 1066) + ten(24001, T0 + 3600, TEN[::-1]),
        7: one(34001, T0, 10002),
    }


def without_round(pages, value=0):
    return {pool: [{**pull, "pool_id": value} for pull in pulls] for pool, pulls in pages.items()}


def old_output(owner, pages):
    """pool_id를 버리던 수집기(bdb6a95)가 돌려주던 형태. poolId 키가 없다."""
    return {"uid": owner["uid"], "server": owner["server"], "pulls": [
        {"poolType": pool, "itemId": str(pull["item"]), "name": None, "rarity": None,
         "time": instant(pull["time"]), "raw_order": order}
        for pool in POOLS for order, pull in enumerate(pages.get(pool, []))
    ]}


def stored_rows(pages, *, legacy):
    """수집 결과가 DB에 남는 (source_key, position, record). legacy는 실제 호스트 저장분처럼 회차 ID가 비어 있다."""
    rows = []
    for pool in POOLS:
        previous, position = None, 0
        for pull in reversed(pages.get(pool, [])):
            stamp = instant(pull["time"])
            position = position + 1 if stamp == previous else 0
            previous = stamp
            rows.append((f"{pool}/{stamp}", position, {
                "banner_type": str(pool),
                "banner_id": None if legacy or not pull["pool_id"] else str(pull["pool_id"]),
                "record_id": None, "item_id": str(pull["item"]), "name": None, "rank": None, "count": None,
                "time": stamp, "offset_minutes": 0, "group": position + 1, "is_sorted": True,
            }))
    return sorted(rows, key=lambda row: row[2]["time"])


def round_ids(pages):
    """한 발주(유형·시각)는 한 회차에 속한다."""
    return {(str(pool), instant(pull["time"])): str(pull["pool_id"])
            for pool, pulls in pages.items() for pull in pulls if pull["pool_id"]}


def filled(rows, pages):
    """계약 3의 기대값: 저장 행에서 빈 회차 ID만 응답 값으로 바뀌고 나머지는 그대로다."""
    ids = round_ids(pages)
    return [
        (*row[:-1], {**row[-1], "banner_id": row[-1]["banner_id"] or ids.get((row[-1]["banner_type"], row[-1]["time"]))})
        for row in rows
    ]


def content(rows):
    """행 번호와 계정을 뺀 저장 내용."""
    return [tuple(row[-3:]) for row in rows]


def view(rows):
    """새로 추가된 행에서 계약이 정한 값만 본다."""
    return [(key, position, record["banner_type"], record["banner_id"], record["item_id"], record["time"],
             record["group"]) for key, position, record in content(rows)]


def round_id(pull):
    value = pull.get("poolId")
    return None if value is None else str(value)


class FakeResponse:
    status_code = 200

    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, size):
        for start in range(0, len(self.content), size):
            yield self.content[start:start + size]


@pytest.fixture
def game(monkeypatch):
    """게임 기록 서버. 유형별 발주를 최신순으로 PAGE건씩 돌려준다. 실제 전송은 하지 않는다."""
    from src.core import gfl2_history

    state = SimpleNamespace(pools={}, page=PAGE)

    def post(session, url, *, data, headers, timeout, allow_redirects, stream):
        assert url == RECORD_URL and headers["Authorization"] == TOKEN
        assert session.trust_env is False and not allow_redirects
        rows = state.pools.get(data["type_id"], [])
        start = int(data.get("next", 0))
        cursor = str(start + state.page) if start + state.page < len(rows) else ""
        body = {"code": 0, "message": "OK", "data": {"list": rows[start:start + state.page], "next": cursor}}
        return FakeResponse(json.dumps(body).encode())

    monkeypatch.setattr(requests.Session, "post", post)
    monkeypatch.setattr(gfl2_history, "_INTERVAL", 0)
    return state


def read(owner=OWNER):
    """수집기가 실제로 돌려주는 값."""
    from src.core import gfl2_history

    return gfl2_history.read_gfl2_history(AUTH, {**owner}, lambda: True)


class Host:
    """격리한 호스트 DB 두 개와 로컬 API. 게임 하나가 실행 중이고 OWNER가 수집 대상이다."""

    def __init__(self, http, history_db):
        self.http = http
        self.history_db = history_db
        self.sent = []

    def seed(self, owner, rows):
        from src.data import database, models

        with database.SessionLocal.begin() as db:
            for key, position, record in rows:
                db.add(models.GachaHistory(**owner, source_key=key, position=position, record=record))
                db.flush()

    def rows(self, owner):
        """커밋된 파일을 읽기 전용으로 다시 연다. (id, game, server, uid, source_key, position, record)"""
        with closing(sqlite3.connect(self.history_db.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT id, game, server, uid, source_key, position, record FROM gacha_history "
                "WHERE game = ? AND server = ? AND uid = ? ORDER BY id",
                (owner["game"], owner["server"], owner["uid"]),
            ).fetchall()
        return [(*row[:-1], json.loads(row[-1])) for row in rows]

    def select(self, owner):
        response = self.http.post(PATH + "/target", json=owner)
        assert response.status_code == 200 and response.json() == {"enabled": True}

    def active(self):
        response = self.http.get(PATH + "/active/gfl2")
        assert response.status_code == 200 and response.json()["runtime_token"]
        return response.json()

    def submit(self, active, data):
        response = self.http.post(PATH + "/collect", json={**active, "data": data})
        return response.status_code, response.json().get("inserted") if response.status_code == 200 else None

    def collect(self, owner=OWNER):
        """호스트의 수집 작업 한 번: 실행 확인 → 게임 서버 조회 → 수집 API. 보낸 저장 요청의 결과를 돌려준다."""
        from src.core import gacha_collection, gfl2_history

        self.sent = []
        gacha_collection.collect_gacha_history(
            game="gfl2", server=owner["server"], uid=owner["uid"], is_current=lambda: True,
            game_paths={"game-1": (GAME,)},
            read_gfl2_history=lambda active, current: gfl2_history.read_gfl2_history(AUTH, active, current),
        )
        return self.sent

    def dashboard(self):
        response = self.http.get(DASHBOARD)
        assert response.status_code == 200
        account, = response.json()["accounts"]
        return account["records"]


@pytest.fixture
def host(isolate_gacha_db, monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool
    from src.api import beholder_routes, gacha_history_routes
    from src.api.dashboard import router as dashboard_router
    from src.core import gacha_collection
    from src.data import database, models
    from src.data.database_coordination import create_database_coordinator

    directory = tmp_path / "homework_helper_data"
    directory.mkdir()
    path = directory / "app_data.db"
    engine = create_engine(f"sqlite:///{path}", poolclass=NullPool)
    event.listen(engine, "connect", database.set_sqlite_pragma)
    sessions = sessionmaker(bind=engine, binds=isolate_gacha_db(directory), autoflush=False)
    coordinator = create_database_coordinator(directory)
    for module in (database, beholder_routes):
        monkeypatch.setattr(module, "base_dir", str(tmp_path))
        monkeypatch.setattr(module, "data_dir", str(directory))
        monkeypatch.setattr(module, "db_path", str(path))
        monkeypatch.setattr(module, "engine", engine)
        monkeypatch.setattr(module, "SessionLocal", sessions)
    monkeypatch.setattr(beholder_routes, "database_coordinator", coordinator)
    # 이력 화면 조회가 인증서 파일과 OS 신뢰 저장소에 닿지 않게 한다.
    monkeypatch.setattr(gacha_history_routes, "gfl2_capture_trusted", lambda: False)

    def get_db():
        with coordinator.acquire_request(PATH), sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(gacha_history_routes.create_gacha_history_router(get_db))
    app.include_router(beholder_routes.router)
    app.include_router(dashboard_router)
    try:
        assert database.prepare_database_startup(coordinator)
        with TestClient(app) as http:
            result = Host(http, directory / "gacha_history.db")

            def local(request_path, payload=None):
                """gacha_collection의 루프백 요청을 같은 앱으로 보낸다. 200이 아니면 실제와 같이 실패한다."""
                if payload is None:
                    response = http.get(request_path)
                else:
                    response = http.post(request_path, json=payload)
                    result.sent.append((
                        response.status_code,
                        response.json().get("inserted") if response.status_code == 200 else None,
                    ))
                if response.status_code != 200:
                    raise ValueError
                return response.json()

            monkeypatch.setattr(gacha_collection, "request_history", local)
            with sessions.begin() as db:
                db.add(models.Process(id="game-1", name="합성", user_preset_id=None, monitoring_path=GAME))
                db.flush()
                db.add(models.ProcessSession(
                    id=1, process_id="game-1", session_owner="process_monitor", session_status="open",
                    start_timestamp=100, lease_token="fixture-1",
                ))
            result.select(OWNER)
            assert result.active() == dict(OWNER, process_id="game-1", session_id=1, runtime_token="fixture-1")
            yield result
    finally:
        engine.dispose()


# --- 수집기 (계약 1) ---------------------------------------------------------------

def test_collector_keeps_every_other_field_of_the_old_output(game):
    game.pools = history()
    result = read()
    assert result.keys() == {"uid", "server", "pulls"}
    rest = [{key: value for key, value in pull.items() if key != "poolId"} for pull in result["pulls"]]
    assert {**result, "pulls": rest} == old_output(OWNER, history())


def test_collector_passes_the_round_id_of_every_pull(game):
    game.pools = history()
    expected = [str(pull["pool_id"]) for pool in POOLS for pull in history().get(pool, [])]
    assert [round_id(pull) for pull in read()["pulls"]] == expected


@pytest.mark.parametrize("empty", [0, "0", None, ""])
def test_collector_reports_an_empty_round_id_as_unknown(game, empty):
    game.pools = {3: ten(empty, T0), 6: one(24001, T0, 1066)}
    assert [round_id(pull) for pull in read()["pulls"]] == [None] * 10 + ["24001"]


# --- 예전 저장분의 재현 근거 ---------------------------------------------------------

def test_legacy_rows_match_what_the_old_collector_output_stored(host):
    host.seed(OTHER, stored_rows(history(), legacy=True))
    assert host.submit(host.active(), old_output(OWNER, history())) == (200, 22)
    assert content(host.rows(OWNER)) == content(host.rows(OTHER))


# --- 예전 저장분 → 새 형태 재수집 (계약 2·3·5·6) ---------------------------------------

def test_recollect_fills_only_the_empty_round_ids_of_legacy_rows(host, game):
    host.seed(OWNER, stored_rows(history(), legacy=True))
    before = host.rows(OWNER)
    assert len(before) == 22 and all(row[-1]["banner_id"] is None for row in before)
    game.pools = history()
    assert host.collect() == [(200, 0)]
    after = host.rows(OWNER)
    assert after == filled(before, history())
    assert all(row[-1]["banner_id"] for row in after)
    listed = host.http.get(PATH, params=OWNER).json()["records"]
    assert listed == [row[-1] for row in after]
    # 같은 수집을 반복해도 달라지지 않는다.
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == after


def test_partly_empty_ten_pull_is_completed_without_touching_known_ids(host, game):
    rows = stored_rows({3: ten(142001, T0)}, legacy=False)
    for _key, position, record in rows:
        if position % 2 == 0:
            record["banner_id"] = None
    host.seed(OWNER, rows)
    before = host.rows(OWNER)
    assert [row[-1]["banner_id"] for row in before] == [None, "142001"] * 5
    game.pools = {3: ten(142001, T0)}
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == filled(before, game.pools)
    assert {row[-1]["banner_id"] for row in host.rows(OWNER)} == {"142001"}


def test_ongoing_banner_gets_one_round_id_for_old_and_new_pulls(host, game):
    old = [pull for n in reversed(range(10)) for pull in ten(24007, T0 + n * 600)]
    host.seed(OWNER, stored_rows({6: old}, legacy=True))
    before = host.rows(OWNER)
    assert len(before) == 100
    # 새 10연차가 응답 맨 앞에 오고 기존 100건의 응답 순번이 열 칸씩 밀린다.
    game.pools = {6: ten(24007, T0 + 6000, TEN[::-1]) + old}
    assert host.collect() == [(200, 10)]
    after = host.rows(OWNER)
    assert after[:100] == filled(before, game.pools)
    assert view(after[100:]) == [
        (f"6/{instant(T0 + 6000)}", n, "6", "24007", str(item), instant(T0 + 6000), n + 1)
        for n, item in enumerate(TEN)
    ]
    assert {row[-1]["banner_id"] for row in after} == {"24007"}
    shown = host.dashboard()
    assert len(shown) == 110 and {record["banner_id"] for record in shown} == {"24007"}
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == after


def test_whole_stored_history_of_the_host_is_filled_in_one_collection(host, game):
    """호스트 저장분과 같은 3,152건(합성 묶음 902개, 저장분 조회 단위 500개를 넘는다)이 한 번의 재수집으로 채워진다."""
    pages = {
        1: [pull for n in reversed(range(150)) for pull in ten(11001 + n // 50, T0 + n * 600)],
        6: [pull for n in reversed(range(400)) for pull in one(24010 + n // 100, T0 + 90000 + n * 60, 1066)]
        + [pull for n in reversed(range(100)) for pull in ten(24001 + n // 25, T0 + n * 600, TEN[::-1])],
        7: [pull for n in reversed(range(252)) for pull in one(34001 + n // 63, T0 + n * 600, 10002)],
    }
    host.seed(OWNER, stored_rows(pages, legacy=True))
    before = host.rows(OWNER)
    assert len(before) == 3152 and len({row[4] for row in before}) == 902
    assert all(row[-1]["banner_id"] is None for row in before)
    game.pools, game.page = pages, 500
    assert host.collect() == [(200, 0)]
    after = host.rows(OWNER)
    assert after == filled(before, pages)
    assert all(row[-1]["banner_id"] for row in after)
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == after


def test_zero_round_id_is_stored_as_unknown_and_filled_later(host, game):
    game.pools = without_round(history())
    assert host.collect() == [(200, 22)]
    unknown = host.rows(OWNER)
    assert [row[-1]["banner_id"] for row in unknown] == [None] * 22
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == unknown
    game.pools = history()
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == filled(unknown, history())


def test_known_round_id_is_not_erased_by_an_empty_one(host, game):
    host.seed(OWNER, stored_rows(history(), legacy=False))
    before = host.rows(OWNER)
    assert all(row[-1]["banner_id"] for row in before)
    game.pools = without_round(history())
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == before


# --- 처음부터 새 형태 (계약 5·6) ------------------------------------------------------

def test_first_collection_stores_round_ids_and_later_pulls_are_appended(host, game):
    game.pools = history()
    assert host.collect() == [(200, 22)]
    first = host.rows(OWNER)
    assert view(first) == [
        (key, position, record["banner_type"], record["banner_id"], record["item_id"], record["time"], record["group"])
        for key, position, record in stored_rows(history(), legacy=False)
    ]
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == first
    game.pools = {**history(), 4: ten(44001, T0 + 9000)}
    assert host.collect() == [(200, 10)]
    after = host.rows(OWNER)
    assert after[:22] == first
    assert [(record["banner_type"], record["banner_id"]) for _key, _position, record in content(after[22:])] == [
        ("4", "44001")] * 10


# --- 충돌 (계약 4) -------------------------------------------------------------------

@pytest.mark.parametrize("where", ["same_ten_pull", "other_type"])
def test_different_round_id_stops_the_whole_collection(host, game, where):
    rows = stored_rows(history(), legacy=True)
    kind, position, other = ("3", 4, "142009") if where == "same_ten_pull" else ("7", 0, "34009")
    record, = [r for _key, p, r in rows if r["banner_type"] == kind and p == position]
    record["banner_id"] = other
    host.seed(OWNER, rows)
    before = host.rows(OWNER)
    # 같은 요청에 채울 수 있는 묶음과 새 유형의 발주가 함께 온다.
    game.pools = {**history(), 4: ten(44001, T0 + 9000)}
    assert host.collect() == [(409, None)]
    assert host.rows(OWNER) == before


# --- 계정 격리와 저장 경계 -------------------------------------------------------------

def test_other_account_with_identical_pulls_is_not_touched(host, game):
    mine = history()
    theirs = {pool: [{**pull, "pool_id": pull["pool_id"] + 5} for pull in pulls] for pool, pulls in mine.items()}
    host.seed(OWNER, stored_rows(mine, legacy=True))
    host.seed(OTHER, stored_rows(mine, legacy=True))
    own, other = host.rows(OWNER), host.rows(OTHER)
    game.pools = mine
    assert host.collect() == [(200, 0)]
    assert host.rows(OWNER) == filled(own, mine)
    assert host.rows(OTHER) == other
    # 수집 대상을 바꾸면 바꾼 계정만 채워진다. 이전 계정으로 시작한 수집은 저장 요청을 보내지 않는다.
    host.select(OTHER)
    game.pools = theirs
    assert host.collect(OWNER) == []
    assert host.collect(OTHER) == [(200, 0)]
    assert host.rows(OTHER) == filled(other, theirs)
    assert host.rows(OWNER) == filled(own, mine)


def test_late_request_for_the_previous_account_fills_nothing(host, game):
    host.seed(OWNER, stored_rows(history(), legacy=True))
    host.seed(OTHER, stored_rows(history(), legacy=True))
    before = host.rows(OWNER), host.rows(OTHER)
    game.pools = history()
    stale, data = host.active(), read()
    host.select(OTHER)
    assert host.submit(stale, data) == (409, None)
    assert (host.rows(OWNER), host.rows(OTHER)) == before


@pytest.mark.parametrize("path", ["", "/preview", "/import"])
def test_round_ids_change_only_through_collection(host, game, path):
    """소녀전선2는 수집 경로로만 저장한다. 저장·미리보기·가져오기는 같은 자료를 거절하고 저장분을 두고 간다."""
    host.seed(OWNER, stored_rows(history(), legacy=True))
    before = host.rows(OWNER)
    game.pools = history()
    payload = {**OWNER, "data": read(), **({"expected": {}} if path == "/import" else {})}
    assert host.http.post(PATH + path, json=payload).status_code == 422
    assert host.rows(OWNER) == before


def test_direct_collect_request_stores_the_same_as_the_collection_job(host, game):
    host.seed(OWNER, stored_rows(history(), legacy=True))
    host.seed(OTHER, stored_rows(history(), legacy=True))
    game.pools = history()
    assert host.collect() == [(200, 0)]
    host.select(OTHER)
    assert host.submit(host.active(), read(OTHER)) == (200, 0)
    assert content(host.rows(OTHER)) == content(host.rows(OWNER))
    assert {record["banner_id"] for _key, _position, record in content(host.rows(OTHER))} == {
        "142001", "24001", "24002", "34001"}


# --- 대시보드 ------------------------------------------------------------------------

def test_dashboard_shows_round_ids_after_legacy_rows_are_filled(host, game):
    def shape(records):
        return [(r["time"], r["banner_type"], r["item_id"], r.get("order_known")) for r in records]

    host.seed(OWNER, stored_rows(history(), legacy=True))
    before = host.dashboard()
    assert len(before) == 22 and all(record["banner_id"] is None for record in before)
    game.pools = history()
    assert host.collect() == [(200, 0)]
    after = host.dashboard()
    assert shape(after) == shape(before)
    ids = round_ids(history())
    assert [record["banner_id"] for record in after] == [
        ids[record["banner_type"], datetime.fromisoformat(record["time"]).astimezone(timezone.utc).isoformat()]
        for record in before
    ]
