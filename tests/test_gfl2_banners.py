"""합성한 소녀전선2 발주 표(GachaData)로 한정 발주의 반천 판정과 대시보드 응답 순서를 확인한다."""

import os
from datetime import datetime, timezone

import pytest

from src.core import gfl2_table
from test_gfl2_table import field, item, table
from test_gacha_gfl2_collection import OWNER, active, result, submit  # noqa: F401
from test_dashboard_gacha_history import DASHBOARD, dashboard  # noqa: F401
from test_gacha_history_storage import client  # noqa: F401

START = 1_765_000_000
END = START + 14 * 86400 - 1
LAST = END - START  # 첫 회차의 마지막 초
DOLL, OTHER_DOLL, WEAPON, STANDARD_DOLL, STANDARD_WEAPON = "1080", "1081", "11056", "1015", "11016"
# 상시 5성이지만 첫 회차 다음 날 하루 동안 지정 발주의 픽업이다.
RERUN, SELECTED = "1021", "1099"


def pool(pool_id, kind, *, start=START, end=END, **strings):
    body = field(1, pool_id) + field(4, kind)
    if start is not None:
        body += field(7, start) + field(8, end)
    for number, text in sorted(strings.items()):
        body += field(int(number[1:]), text.encode())
    return body


POOLS = [
    pool(1001, 1, start=None, f22=f"5:{STANDARD_DOLL}:{RERUN},4:1001", f23=f"5:{STANDARD_WEAPON},4:11007"),
    # 같은 회차에 지정 발주 두 개가 동시에 열린다.
    pool(101, 3, f27=f"5:{DOLL},4:1022:1026"),
    pool(102, 3, f27=f"5:{OTHER_DOLL},4:1022"),
    pool(201, 4, f29=f"5:{WEAPON},4:11055"),
    pool(103, 3, start=END + 1, end=END + 86400, f27=f"5:{RERUN}"),
    # 맞춤·복각(6·7)의 픽업 필드는 자리 표시 값이라 읽지 않는다. 읽으면 아래 상시 5성이 성공으로 바뀐다.
    pool(601, 6, f27=f"5:{STANDARD_DOLL}"),
    pool(701, 7, f29=f"5:{STANDARD_WEAPON}"),
]


@pytest.fixture
def game(tmp_path, monkeypatch):
    data = tmp_path / "GF2_Exilium_Data"
    folder = data / "LocalCache" / "Data" / "Table"
    (folder / "kr").mkdir(parents=True)
    (folder / "kr" / "GachaData.bytes").write_bytes(table(POOLS))
    monkeypatch.setattr(gfl2_table, "_data_dir", lambda: data)
    return folder / "kr" / "GachaData.bytes"


def at(offset):
    return datetime.fromtimestamp(START + offset, timezone.utc).astimezone().isoformat()


def judge(*rows, server="haoplay-kr", catalog=None):
    from src.core.gacha_banner_history import read_banner_windows
    from src.core.gacha_catalog import attach_featured

    account = {"game": "gfl2", "server": server, "records": [
        {"time": time, "banner_scheme": "game", "banner_type": kind, "item_id": item_id, "rank": rank}
        for kind, item_id, time, rank in rows
    ]}
    if catalog is not None:
        account["catalog"] = {item_id: {"rank": rank} for item_id, rank in catalog.items()}
    attach_featured([account], {"gfl2": read_banner_windows("gfl2")})
    return [row.get("featured") for row in account["records"]]


def test_reads_top_rank_pickups_of_limited_banners_and_standard_pool(game):
    assert gfl2_table.read_banners() == [
        {"type": "1", "items": [STANDARD_DOLL, RERUN, STANDARD_WEAPON]},
        {"type": "3", "start": START, "end": END, "items": [DOLL]},
        {"type": "3", "start": START, "end": END, "items": [OTHER_DOLL]},
        {"type": "4", "start": START, "end": END, "items": [WEAPON]},
        {"type": "3", "start": END + 1, "end": END + 86400, "items": [RERUN]},
    ]


def test_limited_banners_lose_only_to_the_standard_pool(game):
    assert judge(
        ("3", DOLL, at(0), "5"), ("3", OTHER_DOLL, at(3600), "5"),  # 동시 배너 어느 쪽 픽업이든 성공
        ("3", STANDARD_DOLL, at(LAST), "5"),  # 상시 5성은 반천 실패
        ("4", WEAPON, at(0), "5"), ("4", STANDARD_WEAPON, at(0), "5"),
        # 상시 5성도 그 품목이 픽업인 같은 유형 회차가 열린 동안(시작·종료 초 포함)에는 성공이다.
        ("3", RERUN, at(LAST), "5"), ("3", RERUN, at(LAST + 1), "5"),
        ("3", RERUN, at(LAST + 86400), "5"), ("3", RERUN, at(LAST + 86401), "5"),
        ("4", RERUN, at(LAST + 1), "5"),
        # 예전에는 미상이던 기간 밖의 한정, 어느 목록에도 없는 5성, 다른 유형의 픽업도 상시 5성이 아니므로 성공이다.
        ("3", DOLL, at(LAST + 1), "5"), ("3", SELECTED, at(0), "5"), ("4", DOLL, at(0), "5"),
    ) == [True, True, False, True, False, False, True, True, False, False, True, True, True]


def test_selection_banners_use_only_the_standard_pool(game):
    assert judge(
        ("6", SELECTED, at(0), "5"), ("6", STANDARD_DOLL, at(0), "5"),
        ("7", WEAPON, at(0), "5"), ("7", STANDARD_WEAPON, at(0), "5"),
        ("6", RERUN, at(LAST + 1), "5"),  # 지정 발주의 픽업 회차는 맞춤·복각에 적용하지 않는다
    ) == [True, False, True, False, False]


def test_other_banners_and_lower_or_unknown_ranks_attach_nothing(game):
    rows = [(kind, item_id, at(0), "5") for kind in ("1", "5", "8", "9", "10") for item_id in (DOLL, STANDARD_DOLL)]
    rows += [("3", "1022", at(0), "4"), ("3", DOLL, at(0), "4"), ("6", STANDARD_DOLL, at(0), "4"),
             ("3", DOLL, at(0), "3"), ("3", DOLL, at(0), None), ("3", STANDARD_DOLL, at(0), None)]
    assert judge(*rows) == [None] * len(rows)


def test_blank_rank_uses_the_catalog_rank(game):
    # 수집한 발주는 등급이 비어 있다. 화면이 빈 등급을 채우는 도감 등급으로 5성을 가린다.
    assert judge(
        ("3", DOLL, at(0), None), ("3", STANDARD_DOLL, at(0), None), ("7", STANDARD_WEAPON, at(0), None),
        ("3", "1022", at(0), None), ("6", SELECTED, at(0), None),
        catalog={DOLL: "5", STANDARD_DOLL: "5", STANDARD_WEAPON: "5", "1022": "4"},
    ) == [True, False, False, None, None]


def test_other_server_and_missing_or_damaged_table_attach_nothing(game, monkeypatch):
    rows = ("3", DOLL, at(0), "5"), ("6", STANDARD_DOLL, at(0), "5")
    assert judge(*rows) == [True, False]
    assert judge(*rows, server="other") == [None, None]
    for damaged in (
        POOLS[1:],  # 상시 발주 없음
        POOLS + [POOLS[0]],  # 상시 발주 중복
        POOLS + [pool(104, 3, f27="5:1080:x")],
        POOLS + [pool(105, 3, start=END, end=START, f27="5:1082")],
    ):
        game.write_bytes(table(damaged))
        stat = game.stat()
        os.utime(game, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
        assert gfl2_table.read_banners() is None and judge(*rows) == [None, None]
    game.unlink()
    assert judge(*rows) == [None, None]
    monkeypatch.setattr(gfl2_table, "_data_dir", lambda: None)
    assert judge(*rows) == [None, None]


def test_reparses_only_when_the_table_changes(game, monkeypatch):
    calls = []
    parse = gfl2_table._parse_banners
    monkeypatch.setattr(gfl2_table, "_parse_banners", lambda folder: calls.append(folder) or parse(folder))
    first = gfl2_table.read_banners()
    assert gfl2_table.read_banners() is first and len(calls) == 1
    game.write_bytes(table(POOLS[:2]))
    stat = game.stat()
    os.utime(game, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    assert len(gfl2_table.read_banners()) == 2 and len(calls) == 2


def stamp(offset):
    return datetime.fromtimestamp(START + offset, timezone.utc).isoformat()


def pull(item_id, offset, order, kind=3):
    return {"poolType": kind, "itemId": item_id, "name": None, "rarity": None,
            "time": stamp(offset), "raw_order": order}


@pytest.fixture
def item_table(game, tmp_path, monkeypatch):
    """한국판 품목 표. 등록된 도감이 없으면 대시보드가 이 표의 이름·등급을 도감으로 붙인다."""
    ranks = {DOLL: 5, OTHER_DOLL: 5, STANDARD_DOLL: 5, SELECTED: 5, WEAPON: 5, "1022": 4}
    folder = game.parent
    folder.joinpath("ItemData.bytes").write_bytes(table([
        item(int(item_id), number, 20 if item_id == WEAPON else 10, rank)
        for number, (item_id, rank) in enumerate(ranks.items(), 1)
    ]))
    folder.parent.joinpath("LangPackageTableKokrData.bytes").write_bytes(table([
        field(1, number) + field(2, f"품목 {item_id}".encode()) for number, item_id in enumerate(ranks, 1)
    ]))
    monkeypatch.setenv("HH_TEST_APPDATA_DIR", str(tmp_path))
    return ranks


def test_dashboard_lists_newest_first_and_judges_blank_ranks_by_catalog(dashboard, active, item_table):  # noqa: F811
    # 최신순 응답을 먼저 저장하고, 나중에 늦게 반영된 과거 기록을 덧붙여 DB 위치와 시각 순서를 어긋나게 한다.
    first = pull(DOLL, 7200, 0), pull("1022", 3600, 1), pull(STANDARD_DOLL, 60, 2)
    submit(dashboard, active, result(*first), 3)
    submit(dashboard, active, result(*first, pull(OTHER_DOLL, 0, 3), pull(WEAPON, 30, 0, kind=4),
                                     pull(SELECTED, 50, 0, kind=6), pull(STANDARD_DOLL, 40, 1, kind=6)), 4)
    response = dashboard.get(DASHBOARD)
    assert response.status_code == 200
    account, = response.json()["accounts"]
    # 저장된 등급은 비어 있다. 판정보다 먼저 붙은 도감 등급이 있어야 5성을 가릴 수 있다.
    assert {r["rank"] for r in account["records"]} == {None}
    assert {item_id: entry["rank"] for item_id, entry in account["catalog"].items()} == {
        item_id: str(rank) for item_id, rank in item_table.items()
    }
    rows = [(r["banner_type"], r["item_id"], r.get("featured")) for r in account["records"]]
    assert rows == [("3", DOLL, True), ("3", "1022", None), ("3", STANDARD_DOLL, False),
                    ("6", SELECTED, True), ("6", STANDARD_DOLL, False),
                    ("4", WEAPON, True), ("3", OTHER_DOLL, True)]
    times = [datetime.fromisoformat(r["time"]) for r in account["records"]]
    assert times == sorted(times, reverse=True)
