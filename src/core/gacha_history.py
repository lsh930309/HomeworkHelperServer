"""선택한 게임 계정의 가챠 입력을 원본 순서로 읽는다. 수집·저장·병합은 하지 않는다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


def _text(value) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("비어 있거나 잘못된 문자열입니다.")
    return value


def _digits(value, *, optional=False) -> str | None:
    if value is None and optional:
        return None
    if type(value) is int:
        value = str(value)
    if not _text(value).isascii() or not value.isdecimal():
        raise ValueError("숫자 필드가 올바르지 않습니다.")
    return value


def _objects(value) -> list[dict]:
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError("기록 목록의 형식이 올바르지 않습니다.")
    return value


def _offset_minutes(raw: str, zone: int | None) -> int | None:
    try:
        stamp = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
    except ValueError:
        raise ValueError("기록 시각이 올바르지 않습니다.") from None
    if len(raw) < 19 or raw[10] not in " T":
        raise ValueError("기록 시각에 날짜와 시각이 필요합니다.")
    offset = stamp.utcoffset()
    if offset is None:
        return None if zone is None else zone * 60
    seconds = offset.total_seconds()
    if seconds % 60 or (zone is not None and seconds != zone * 3600):
        raise ValueError("시각과 시간대가 맞지 않습니다.")
    return int(seconds // 60)


def _wuwa_item_id(value) -> str | None:
    if value is None or (type(value) is int and value <= 0):
        return None
    item_id = _digits(value)
    return item_id if item_id.strip("0") else None


def _record(row: dict, game: str, zone: int | None, *, raw_page: bool) -> dict:
    wuwa = game == "wuwa"
    raw_time = _text(row.get("time"))
    name = row.get("name")
    if wuwa:
        record_id = banner_id = None
        item_id = _wuwa_item_id(row.get("resourceId"))
        group, is_sorted = row.get("group"), row.get("isSorted")
        if group is not None and type(group) is not int:
            raise ValueError("명조 기록의 묶음 값이 올바르지 않습니다.")
        if is_sorted is not None and type(is_sorted) is not bool:
            raise ValueError("명조 기록의 정렬 표시가 올바르지 않습니다.")
    else:
        # UIGF의 품목·배너 ID는 문자도 쓸 수 있고, 기록 ID는 숫자 문자열이다.
        identifier = _digits if raw_page else _text
        record_id = _digits(_text(row.get("id")))
        item_id = identifier(row.get("item_id"))
        banner_id = identifier(row["gacha_id"]) if row.get("gacha_id") is not None else None
    record = {
        "banner_type": _digits(row.get("cardPoolType" if wuwa else "gacha_type")),
        "banner_id": banner_id,
        "record_id": record_id,
        "item_id": item_id,
        "name": _text(name) if wuwa or name is not None else None,
        "rank": _digits(row.get("qualityLevel" if wuwa else "rank_type"), optional=not wuwa),
        "time": raw_time,
        "offset_minutes": _offset_minutes(raw_time, zone),
        "count": _digits(row.get("count"), optional=True),
    }
    if wuwa:
        record.update(group=group, is_sorted=is_sorted)
    return record


def _owner(value) -> str:
    return str(value) if type(value) is int and value >= 0 else _text(value)


def _check_owner(source: dict, server: str, uid: str) -> None:
    if "server" in source and source["server"] != server:
        raise ValueError("선택한 서버와 다릅니다.")
    for key in ("playerId", "uid"):
        if key in source and _owner(source[key]) != uid:
            raise ValueError("선택한 계정과 다릅니다.")


def _rng_records(data: dict, server: str, uid: str) -> list[dict]:
    """rng.moe의 bindUid는 계정, 각 행의 uid는 개별 획득 기록을 식별한다."""
    payload = data.get("data")
    profiles = payload.get("profiles") if isinstance(payload, dict) else None
    if not isinstance(profiles, dict) or not all(isinstance(p, dict) for p in profiles.values()):
        raise ValueError("rng.moe 프로필 형식이 올바르지 않습니다.")
    matches = [
        p for p in profiles.values()
        if type(p.get("bindUid")) is int and p["bindUid"] > 0 and str(p["bindUid"]) == uid
    ]
    if len(matches) != 1:
        raise ValueError("선택한 rng.moe 계정을 특정할 수 없습니다.")
    profile = matches[0]
    _check_owner(profile, server, uid)
    stores = profile.get("stores")
    if not isinstance(stores, dict):
        raise ValueError("rng.moe 기록 저장소가 없습니다.")
    sources = [s for s in stores.values() if isinstance(s, dict) and "items" in s]
    if len(sources) != 1 or sources[0].get("region") != server:
        raise ValueError("선택한 서버의 기록 저장소를 특정할 수 없습니다.")
    store = sources[0]
    _check_owner(store, server, uid)
    items = store["items"]
    if not isinstance(items, dict):
        raise ValueError("rng.moe 배너 목록이 올바르지 않습니다.")

    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    records = []
    seen = set()
    for category, rows in items.items():
        for row in _objects(rows):
            if any(type(row.get(key)) is not int for key in ("gachaType", "gacha", "id", "rarity", "no")):
                raise ValueError("rng.moe 획득 정보가 올바르지 않습니다.")
            if category != _digits(row["gachaType"]) or type(row.get("manual")) is not bool:
                raise ValueError("rng.moe 분류 또는 입력 방식이 올바르지 않습니다.")
            record_id = _digits(_text(row.get("uid")))
            if record_id in seen:
                raise ValueError("rng.moe 기록 ID가 중복됩니다.")
            seen.add(record_id)
            stamp = row.get("timestamp")
            if type(stamp) is not int or not 10**12 <= stamp < 10**13:
                raise ValueError("rng.moe 밀리초 시각이 올바르지 않습니다.")
            instant = epoch + timedelta(milliseconds=stamp)
            records.append({
                "banner_type": category,
                "banner_id": _digits(row["gacha"]),
                "record_id": record_id,
                "item_id": _digits(row["id"]),
                "name": None,
                "rank": _digits(row["rarity"]),
                "time": instant.isoformat(timespec="milliseconds"),
                "timestamp_ms": stamp,
                "offset_minutes": 0,
                "count": None,
                "no": row["no"],
                "manual": row["manual"],
            })
    return records


def check_history_owner(*, game: str, server: str, uid: str) -> None:
    _text(server)
    _text(uid)
    if game not in ("wuwa", "zzz"):
        raise ValueError("지원하지 않는 게임입니다.")


def read_history(data: dict, *, game: str, server: str, uid: str) -> dict:
    """입력 전체가 선택과 일치할 때만 반환한다. 서버가 생략되면 검증 여부를 구분한다."""
    check_history_owner(game=game, server=server, uid=uid)
    if not isinstance(data, dict):
        raise ValueError("지원하지 않는 게임 또는 입력 형식입니다.")
    _check_owner(data, server, uid)
    if "data" in data:
        if (game != "zzz" or data.get("game") != "zzz"
                or type(data.get("version")) is not int or data["version"] != 1
                or any(k in data for k in ("nap", "list", "pulls"))):
            raise ValueError("지원하지 않는 rng.moe 백업 형식입니다.")
        return {
            "format": "rng.moe",
            "game": game,
            "server": server,
            "uid": uid,
            "lang": None,
            "server_verified": True,
            "records": _rng_records(data, server, uid),
        }
    profile = data
    raw_page = False
    lang = None
    if game == "wuwa":
        if "playerId" not in data or "nap" in data or "list" in data:
            raise ValueError("명조 계정과 기록이 필요합니다.")
        rows = _objects(data.get("pulls"))
        zone = None
    else:
        if "pulls" in data or ("nap" in data) == ("list" in data):
            raise ValueError("젠존제 프로필 또는 원본 페이지가 필요합니다.")
        raw_page = "list" in data
        if raw_page:
            zone = data.get("region_time_zone")
        else:
            matches = [
                entry for entry in _objects(data["nap"])
                if _owner(entry.get("uid")) == uid and ("server" not in entry or entry["server"] == server)
            ]
            if len(matches) != 1:
                raise ValueError("선택한 젠존제 프로필을 특정할 수 없습니다.")
            profile = matches[0]
            _check_owner(profile, server, uid)
            zone = profile.get("timezone")
            if profile.get("lang") is not None:
                lang = _text(profile["lang"])
        rows = _objects(profile.get("list"))
        if raw_page and not rows:
            raise ValueError("빈 페이지의 계정을 확인할 수 없습니다.")

    if zone is not None:
        if type(zone) is not int:
            raise ValueError("서버 시간대는 정수여야 합니다.")
        # 젠존제 원본의 region_time_zone은 UTC+8 기준 차이, UIGF의 timezone은 UTC 기준이다.
        if raw_page:
            zone += 8
        if not -12 <= zone <= 14:
            raise ValueError("서버 시간대가 올바르지 않습니다.")
    records = []
    for row in rows:
        if raw_page and "uid" not in row:
            raise ValueError("페이지 기록에 계정이 없습니다.")
        _check_owner(row, server, uid)
        records.append(_record(row, game, zone, raw_page=raw_page))

    # 프로필에 서버가 없으면 모든 기록에서 일치해야 검증된 것으로 본다.
    server_verified = "server" in data or "server" in profile
    if not server_verified and rows:
        server_verified = all("server" in row for row in rows)
    return {
        "game": game,
        "server": server,
        "uid": uid,
        "lang": lang,
        "server_verified": server_verified,
        "records": records,
    }
