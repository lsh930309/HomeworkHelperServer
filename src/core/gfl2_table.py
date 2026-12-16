"""설치된 소녀전선2 한국판 클라이언트의 품목 표에서 이름·종류·등급을 읽는다.

게임 파일은 읽기만 한다. Player.log에서는 데이터 폴더 경로 줄만 찾고 다른 줄은 보존하지 않는다.
표를 찾거나 해석하지 못하면 출처 없음(None)으로 처리해 공개 도감만 쓴다.
"""

import os
import re
import struct
from pathlib import Path

_SUBSYSTEMS = re.compile(r"\[Subsystems\] Discovering subsystems at path (.+)/UnitySubsystems\s*")
_KINDS = {10: "character", 20: "weapon"}
_cache = None  # ((ItemData mtime, Lang mtime, 표 폴더), 품목 표)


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
        # 같은 ID가 두 번 나오면 어느 쪽도 쓰지 않는다.
        rows[str(item_id)] = None if str(item_id) in rows else (name, kind, rank)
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
            items[item_id] = name, row[1], str(row[2])
    return items


def read_items():
    """{품목 ID: (한국어 이름, 'character'|'weapon', 등급 문자열)}. 표가 없거나 형식이 다르면 None."""
    global _cache
    try:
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
