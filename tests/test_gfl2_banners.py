"""합성한 소녀전선2 발주 표(GachaData)로 한정 발주의 픽업·픽뚫 판정과 대시보드 응답 순서를 확인한다."""

import os
from datetime import datetime, timezone

import pytest

from src.core import gfl2_table
from test_gfl2_table import field, table
from test_gacha_gfl2_collection import OWNER, active, result, submit  # noqa: F401
from test_dashboard_gacha_history import DASHBOARD, dashboard  # noqa: F401
from test_gacha_history_storage import client  # noqa: F401

START = 1_765_000_000
END = START + 14 * 86400 - 1
DOLL, OTHER_DOLL, WEAPON, STANDARD_DOLL, STANDARD_WEAPON = "1080", "1081", "11056", "1015", "11016"


def pool(pool_id, kind, *, start=START, end=END, **strings):
    body = field(1, pool_id) + field(4, kind)
    if start is not None:
        body += field(7, start) + field(8, end)
    for number, text in sorted(strings.items()):
        body += field(int(number[1:]), text.encode())
    return body


POOLS = [
    pool(1001, 1, start=None, f22=f"5:{STANDARD_DOLL}:1021,4:1001", f23=f"5:{STANDARD_WEAPON},4:11007"),
    # 같은 회차에 한정 인형 배너 두 개가 동시에 열린다.
    pool(101, 3, f27=f"5:{DOLL},4:1022:1026"),
    pool(102, 3, f27=f"5:{OTHER_DOLL},4:1022"),
    pool(201, 4, f29=f"5:{WEAPON},4:11055"),
    # 선택형(6)은 후보가 있어도 판정에 쓰지 않는다.
    pool(601, 6, f27="5:1099"),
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


def account(*rows, server="haoplay-kr"):
    return {"game": "gfl2", "server": server, "records": [
        {"time": time, "banner_scheme": "game", "banner_type": kind, "item_id": item, "rank": rank}
        for kind, item, time, rank in rows
    ]}


def judge(*rows, server="haoplay-kr"):
    from src.core.gacha_banner_history import read_banner_windows
    from src.core.gacha_catalog import attach_featured

    accounts = [account(*rows, server=server)]
    attach_featured(accounts, {"gfl2": read_banner_windows("gfl2")})
    return [row.get("featured") for row in accounts[0]["records"]]


def test_reads_only_top_rank_pickups_and_standard_pool(game):
    assert gfl2_table.read_banners() == [
        {"type": "1", "items": [STANDARD_DOLL, "1021", STANDARD_WEAPON]},
        {"type": "3", "start": START, "end": END, "items": [DOLL]},
        {"type": "3", "start": START, "end": END, "items": [OTHER_DOLL]},
        {"type": "4", "start": START, "end": END, "items": [WEAPON]},
    ]


def test_concurrent_banners_standard_and_unknown(game):
    assert judge(
        ("3", DOLL, at(0), None), ("3", OTHER_DOLL, at(3600), "5"),  # 동시 배너 어느 쪽 픽업이든 성공
        ("3", STANDARD_DOLL, at(END - START), None),  # 종료 초 포함, 상시 5성은 픽뚫
        ("3", DOLL, at(END - START + 1), None),  # 기간 밖의 한정은 미상
        ("3", "1099", at(0), None),  # 어느 목록에도 없으면 미상
        ("4", WEAPON, at(0), None), ("4", DOLL, at(0), None),  # 유형별 배너만 대조
        ("4", STANDARD_WEAPON, at(0), "5"),
        ("6", "1099", at(0), "5"), ("7", STANDARD_DOLL, at(0), "5"),  # 선택형은 판정하지 않는다
        ("1", STANDARD_DOLL, at(0), "5"),  # 상시 발주는 픽업 경쟁이 없다
        ("3", "1022", at(0), "4"), ("3", DOLL, at(0), "4"),  # 5성 외 등급은 판정하지 않는다
    ) == [True, True, False, None, None, True, None, False, None, None, None, None, None]


def test_other_server_and_missing_or_damaged_table_attach_nothing(game, monkeypatch):
    row = ("3", DOLL, at(0), None)
    assert judge(row, server="other") == [None]
    for damaged in (
        POOLS[1:],  # 상시 발주 없음
        POOLS + [POOLS[0]],  # 상시 발주 중복
        POOLS + [pool(103, 3, f27="5:1080:x")],
        POOLS + [pool(104, 3, start=END, end=START, f27="5:1082")],
    ):
        game.write_bytes(table(damaged))
        stat = game.stat()
        os.utime(game, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
        assert gfl2_table.read_banners() is None and judge(row) == [None]
    game.unlink()
    assert judge(row) == [None]
    monkeypatch.setattr(gfl2_table, "_data_dir", lambda: None)
    assert judge(row) == [None]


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


def pull(item, offset, order, kind=3):
    return {"poolType": kind, "itemId": item, "name": None, "rarity": None,
            "time": stamp(offset), "raw_order": order}


def test_dashboard_lists_newest_first_and_marks_pickups(dashboard, active, game):  # noqa: F811
    # 최신순 응답을 먼저 저장하고, 나중에 늦게 반영된 과거 기록을 덧붙여 DB 위치와 시각 순서를 어긋나게 한다.
    submit(dashboard, active, result(pull(DOLL, 7200, 0), pull("1022", 3600, 1), pull(STANDARD_DOLL, 60, 2)), 3)
    submit(dashboard, active, result(pull(DOLL, 7200, 0), pull("1022", 3600, 1), pull(STANDARD_DOLL, 60, 2),
                                     pull(OTHER_DOLL, 0, 3), pull(WEAPON, 30, 0, kind=4)), 2)
    response = dashboard.get(DASHBOARD)
    assert response.status_code == 200
    account, = response.json()["accounts"]
    rows = [(r["banner_type"], r["item_id"], r.get("featured")) for r in account["records"]]
    assert rows == [("3", DOLL, True), ("3", "1022", None), ("3", STANDARD_DOLL, False),
                    ("4", WEAPON, True), ("3", OTHER_DOLL, True)]
    times = [datetime.fromisoformat(r["time"]) for r in account["records"]]
    assert times == sorted(times, reverse=True)
