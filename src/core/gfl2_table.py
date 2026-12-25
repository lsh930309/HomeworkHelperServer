"""설치된 소녀전선2 한국판 클라이언트의 품목·발주 표에서 이름·종류·등급·아이콘 키와 발주 회차를 읽는다.

게임 파일은 읽기만 한다. Player.log에서는 데이터 폴더 경로 줄만 찾고 다른 줄은 보존하지 않는다.
표를 찾거나 해석하지 못하면 출처 없음(None)으로 처리한다. 이때 새 도감 품목은 등록을 보류한다.
"""

import os
import re
import struct
from collections import Counter
from pathlib import Path

_SUBSYSTEMS = re.compile(r"\[Subsystems\] Discovering subsystems at path (.+)/UnitySubsystems\s*")
_KINDS = {10: "character", 20: "weapon"}
_MAX_ICON_KEY = 128
_ICON_KEY = re.compile(r"[A-Za-z0-9_]+")
_WEAPON_KEY = re.compile(r"Weapon_[A-Za-z0-9]+(?:[_-][A-Za-z0-9]+)*")
_cache = None  # ((ItemData mtime, Lang mtime, 표 폴더), 품목 표)
_banner_cache = None  # ((GachaData mtime, 표 폴더), 발주 회차)
# 지정(3)·군비 강화(4) 발주의 픽업 필드. 맞춤·복각(6·7)은 이 필드가 자리 표시 값이고
# 판정에 상시 발주(1001)의 5성 후보만 쓰므로 회차를 읽지 않는다.
_PICKUPS = {3: 27, 4: 29}
_STANDARD_POOL = 1001


def _data_dir():
    """게임이 마지막 실행 때 기록한 데이터 폴더. 자격 증명이 있을 수 있는 나머지 줄은 버린다."""
    profile = os.environ.get("USERPROFILE")
    if not profile:
        return None
    log = Path(profile, "AppData", "LocalLow", "SunBorn", "EXILIUM", "Player.log")
    try:
        with log.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if match := _SUBSYSTEMS.fullmatch(line):
                    return Path(match[1])
    except OSError:
        return None
    return None


def _varint(data, i):
    value = shift = 0
    while True:
        byte = data[i]
        i += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, i


def _fields(data):
    i, end = 0, len(data)
    while i < end:
        key, i = _varint(data, i)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _varint(data, i)
        elif wire in (1, 2, 5):
            size = {1: 8, 5: 4}.get(wire)
            if size is None:
                size, i = _varint(data, i)
            if i + size > end:
                raise ValueError("표 자료가 잘렸습니다.")
            value = data[i:i + size]
            i += size
        else:
            raise ValueError("알 수 없는 표 형식입니다.")
        yield number, wire, value


def _records(path):
    # 앞 4바이트는 머리말 길이이고, 그 뒤는 레코드 목록(필드 1)의 평문 protobuf다.
    data = path.read_bytes()
    if len(data) < 4:
        raise ValueError("표 자료가 잘렸습니다.")
    start = 4 + struct.unpack("<I", data[:4])[0]
    if start > len(data):
        raise ValueError("표 머리말이 파일보다 깁니다.")
    for number, wire, value in _fields(memoryview(data)[start:]):
        if number == 1 and wire == 2:
            yield value


def valid_icon_key(key, kind):
    """표와 공개 이미지 주소 모두 장비 코드 내부의 하이픈만 추가로 허용한다."""
    pattern = _WEAPON_KEY if kind == "weapon" else _ICON_KEY
    return isinstance(key, str) and len(key) <= _MAX_ICON_KEY and pattern.fullmatch(key) is not None


def unique_weapon_keys(items):
    """설치 그림과 공개 그림 모두 한 장비에만 연결되는 키로 찾는다."""
    keys = {item_id: key for item_id, (_, kind, _, key) in items.items()
            if kind == "weapon" and valid_icon_key(key, kind)}
    counts = Counter(keys.values())
    return {item_id: key for item_id, key in keys.items() if counts[key] == 1}


def _parse(table):
    rows = {}
    for record in _records(table / "kr" / "ItemData.bytes"):
        fields = {}
        for number, wire, value in _fields(record):
            fields.setdefault(number, (wire, value))
        kind = _KINDS.get(fields.get(6, (0, 0))[1])
        if kind is None:
            continue
        item_id, rank = fields[1][1], fields.get(9, (0, 0))[1]
        if not 1 <= rank <= 5:
            raise ValueError("품목 등급 형식이 바뀌었습니다.")
        name = dict((n, v) for n, w, v in _fields(fields[2][1]) if w == 0).get(1) if 2 in fields else None
        # 예: Item_Icon_Gun_AsteriaSSR, Weapon_QBZ-191_4. 규격이 다르면 키만 버린다.
        wire, raw = fields.get(8, (0, b""))
        icon = None
        if wire == 2 and len(raw) <= _MAX_ICON_KEY:
            key = bytes(raw).decode("ascii", errors="replace")
            if valid_icon_key(key, kind):
                icon = key
        # 같은 ID가 두 번 나오면 어느 쪽도 쓰지 않는다.
        rows[str(item_id)] = None if str(item_id) in rows else (name, kind, rank, icon)
    if not any(rows.values()):
        raise ValueError("인형·장비 품목을 찾지 못했습니다.")

    wanted = {row[0] for row in rows.values() if row}
    names = {}
    for record in _records(table / "LangPackageTableKokrData.bytes"):
        fields = dict((n, v) for n, w, v in _fields(record))
        if fields.get(1) in wanted and 2 in fields:
            names[fields[1]] = bytes(fields[2]).decode("utf-8")
    items = {}
    for item_id, row in rows.items():
        name = row and names.get(row[0], "").strip()
        if name and len(name) <= 128:
            items[item_id] = name, row[1], str(row[2]), row[3]
    return items


def _top_ids(raw):
    """'5:1080:1081,4:1022' 형식에서 5성 ID만 고른다. 형식이 다르면 표 전체를 버린다."""
    top = set()
    for group in bytes(raw).decode("ascii").split(","):
        rank, *ids = group.split(":")
        if not ids or not all(part.isdecimal() and part[0] != "0" for part in (rank, *ids)):
            raise ValueError("발주 후보 형식이 바뀌었습니다.")
        if rank == "5":
            top.update(ids)
    return top


def _parse_banners(table):
    windows, standard = [], None
    for record in _records(table / "kr" / "GachaData.bytes"):
        fields = {}
        for number, wire, value in _fields(record):
            fields.setdefault(number, (wire, value))
        pool, kind = fields.get(1, (0, 0))[1], fields.get(4, (0, 0))[1]
        if pool == _STANDARD_POOL:
            if standard is not None:
                raise ValueError("상시 발주가 두 번 나옵니다.")
            standard = _top_ids(fields[22][1]) | _top_ids(fields[23][1])
        elif kind in _PICKUPS:
            start, end = fields[7], fields[8]
            if start[0] != 0 or end[0] != 0 or not 0 < start[1] < end[1]:
                raise ValueError("발주 기간 형식이 바뀌었습니다.")
            items = _top_ids(fields[_PICKUPS[kind]][1])
            if items:
                windows.append({"type": str(kind), "start": start[1], "end": end[1], "items": sorted(items)})
    if not standard or not windows:
        raise ValueError("상시·한정 발주를 찾지 못했습니다.")
    # 상시 발주는 기간이 없다. 기간 없는 항목은 상시 후보 목록만 뜻한다.
    return [{"type": "1", "items": sorted(standard)}, *windows]


def read_banners():
    """[상시 {'type':'1','items'}, 한정 {'type':'3'|'4','start','end','items'}...]. 5성 ID만 담는다.

    시각은 한국판 표의 Unix 초이며 종료 초를 포함한다. 표가 없거나 형식이 다르면 None.
    """
    global _banner_cache
    try:
        data = _data_dir()
        if data is None:
            return None
        table = data / "LocalCache" / "Data" / "Table"
        key = (table / "kr" / "GachaData.bytes").stat().st_mtime_ns, table
        if _banner_cache is None or _banner_cache[0] != key:
            _banner_cache = key, _parse_banners(table)
        return _banner_cache[1]
    except (OSError, ValueError, KeyError, TypeError, IndexError, UnicodeDecodeError):
        return None


def read_items(data: Path | None = None):
    """{품목 ID: (한국어 이름, 'character'|'weapon', 등급 문자열, 아이콘 키 또는 None)}.

    데이터 폴더를 생략하면 마지막 실행 경로를 쓴다. 표가 없거나 형식이 다르면 None.
    """
    global _cache
    try:
        if data is None:
            data = _data_dir()
        if data is None:
            return None
        table = data / "LocalCache" / "Data" / "Table"
        key = ((table / "kr" / "ItemData.bytes").stat().st_mtime_ns,
               (table / "LangPackageTableKokrData.bytes").stat().st_mtime_ns, table)
        if _cache is None or _cache[0] != key:
            _cache = key, _parse(table)
        return _cache[1]
    except (OSError, ValueError, KeyError, TypeError, IndexError, UnicodeDecodeError):
        return None
