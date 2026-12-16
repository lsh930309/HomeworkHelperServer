"""합성한 소녀전선2 클라이언트 표로 경로 탐색·해석·캐시·실패 처리를 확인한다."""

import os
import struct

import pytest

from src.core import gfl2_table

# conftest가 검사마다 실제 탐색을 막기 전에 원래 함수를 보관해 합성 로그로만 시험한다.
data_dir = gfl2_table._data_dir


def varint(value):
    out = bytearray()
    while True:
        byte, value = value & 0x7F, value >> 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    return varint(number << 3 | 2) + varint(len(value)) + value


def table(records, header=b"hdr"):
    body = b"".join(field(1, r) for r in records)
    return struct.pack("<I", len(header)) + header + body


def item(item_id, lang, kind, rank, icon=b"Icon"):
    return (field(1, item_id) + field(2, field(1, lang)) + field(6, kind)
            + field(8, icon) + field(9, rank) + field(20, b"Character"))


ITEMS = [item(1080, 501, 10, 5, b"Item_Icon_Gun_AsteriaSSR"), item(10803, 502, 20, 5, b"Weapon_Asteria_5"),
         item(10131, 503, 20, 3, "무기".encode()), item(7, 504, 1, 1)]
LANG = [field(1, 501) + field(2, "아스테리아".encode()), field(1, 502) + field(2, "참회의 나침반".encode()),
        field(1, 503) + field(2, "구형 UMP9".encode()), field(1, 504) + field(2, "기타".encode())]


@pytest.fixture
def game(tmp_path, monkeypatch):
    data = tmp_path / "GF2_Exilium_Data"
    folder = data / "LocalCache" / "Data" / "Table"
    (folder / "kr").mkdir(parents=True)
    (folder / "kr" / "ItemData.bytes").write_bytes(table(ITEMS))
    (folder / "LangPackageTableKokrData.bytes").write_bytes(table(LANG))
    monkeypatch.setattr(gfl2_table, "_data_dir", lambda: data)
    return folder


def test_reads_names_kinds_ranks_and_icon_keys(game):
    # 형식이 다른 아이콘 키는 그 품목의 키만 버리고 이름·등급은 유지한다.
    assert gfl2_table.read_items() == {
        "1080": ("아스테리아", "character", "5", "Item_Icon_Gun_AsteriaSSR"),
        "10803": ("참회의 나침반", "weapon", "5", "Weapon_Asteria_5"),
        "10131": ("구형 UMP9", "weapon", "3", None),
    }


def test_weapon_code_internal_hyphens_are_preserved_without_relaxing_other_keys(game):
    valid = ["Weapon_AK-Alfa_3", "Weapon_QBZ-191_4", "Weapon_SPAS-12_4", "Weapon_" + "x" * 121]
    malformed = ["Weapon_-Alpha", "Weapon_Alpha-", "Weapon_A--B", "Weapon_A-_B",
                 "Weapon_A/../B", "Weapon_A%2fB", "Weapon_A?B", "Weapon_" + "x" * 122]
    rows = [item(10000 + index, 503, 20, 3, key.encode()) for index, key in enumerate(valid + malformed)]
    rows.append(item(1080, 501, 10, 5, b"Item_Icon_Gun_Asteria-SSR"))
    (game / "kr" / "ItemData.bytes").write_bytes(table(rows))
    items = gfl2_table.read_items()
    for index, key in enumerate(valid + malformed):
        assert items[str(10000 + index)] == ("구형 UMP9", "weapon", "3", key if key in valid else None)
    assert items["1080"] == ("아스테리아", "character", "5", None)


def test_player_log_only_yields_data_folder(tmp_path, monkeypatch):
    log = tmp_path / "AppData" / "LocalLow" / "SunBorn" / "EXILIUM" / "Player.log"
    log.parent.mkdir(parents=True)
    log.write_text("token=secret\n[Subsystems] Discovering subsystems at path "
                   "C:/GF2Exilium/GF2 Game/GF2_Exilium_Data/UnitySubsystems\nmore\n", encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert data_dir().as_posix() == "C:/GF2Exilium/GF2 Game/GF2_Exilium_Data"
    log.write_text("no path here\n", encoding="utf-8")
    assert data_dir() is None
    monkeypatch.delenv("USERPROFILE")
    assert data_dir() is None


@pytest.mark.parametrize("damage", ["header", "truncated", "rank", "no-items", "missing"])
def test_damaged_tables_mean_no_source(game, damage):
    items = game / "kr" / "ItemData.bytes"
    raw = table(ITEMS)
    if damage == "header":
        items.write_bytes(struct.pack("<I", len(raw)) + raw[4:])
    elif damage == "truncated":
        items.write_bytes(raw[:-3])
    elif damage == "rank":
        items.write_bytes(table(ITEMS + [item(1099, 501, 10, 9)]))
    elif damage == "no-items":
        items.write_bytes(table([item(7, 504, 1, 1)]))
    else:
        (game / "LangPackageTableKokrData.bytes").unlink()
    assert gfl2_table.read_items() is None


def test_reparses_only_when_a_table_changes(game, monkeypatch):
    calls = []
    parse = gfl2_table._parse
    monkeypatch.setattr(gfl2_table, "_parse", lambda folder: calls.append(folder) or parse(folder))
    first = gfl2_table.read_items()
    assert gfl2_table.read_items() is first and len(calls) == 1
    items = game / "kr" / "ItemData.bytes"
    items.write_bytes(table(ITEMS[:1]))
    stat = items.stat()
    os.utime(items, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    assert gfl2_table.read_items() == {"1080": ("아스테리아", "character", "5", "Item_Icon_Gun_AsteriaSSR")} and len(calls) == 2


def test_duplicate_ids_are_not_resolved(game):
    (game / "kr" / "ItemData.bytes").write_bytes(table(ITEMS + [item(1080, 502, 10, 4)]))
    assert "1080" not in gfl2_table.read_items()
