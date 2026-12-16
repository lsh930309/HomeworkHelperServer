"""선택한 게임 계정의 가챠 입력을 원본 순서로 읽는다. 수집·저장·병합은 하지 않는다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

from src.core.gacha_exilium import exilium_records
from src.core.star_rail_station import decompress_srs


MAX_BACKUP_BYTES = 16 * 1024 * 1024
GFL2_PULL_FIELDS = frozenset({"poolType", "poolId", "itemId", "name", "rarity", "time", "raw_order"})


# rng.moe 배너 번호에서 젠존제 채널 번호로 변환한다. 102·103은 StarDB의 복각 확장이다.
ZZZ_RNG_CHANNELS = {"1001": "1", "2001": "2", "3001": "3", "5001": "5", "12001": "102", "13001": "103"}
ZZZ_RNG_POOLS = {channel: pool for pool, channel in ZZZ_RNG_CHANNELS.items()}


class SRSProfileRequired(ValueError):
    """Star Rail Station의 로컬 탭에는 게임 계정 번호가 없다."""

    def __init__(self, keys: tuple[str, ...]):
        super().__init__("Star Rail Station 프로필을 선택하세요.")
        self.keys = keys


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("백업에 같은 필드가 여러 번 있습니다.")
    return fields


def parse_backup_json(text: str) -> dict:
    """파일과 대시보드 모두 중복된 필드를 덮어쓰지 않고 거절한다."""
    data = json.loads(text, object_pairs_hook=_unique_fields)
    if not isinstance(data, dict):
        raise ValueError
    return data


def backup_snapshot(text: str) -> dict:
    """키 순서와 3 / 3.0 표기 차이만 무시한다. true와 1, 큰 정수, 배열 순서는 구별한다."""
    def number(token):
        value = Decimal(token)
        if not value.is_finite():
            raise ValueError
        return (value,)

    return json.loads(text, object_pairs_hook=_unique_fields, parse_int=number,
                      parse_float=number, parse_constant=number)


def read_backup_file(path: Path, *, srs_profile: str | None = None, uid: str | None = None) -> dict:
    """지정한 백업만 읽고 SRS는 선택한 프로필을 스타레일 교환 형식으로 변환한다."""
    try:
        if not path.is_file():
            raise ValueError
        with path.open("rb") as stream:
            raw = stream.read(MAX_BACKUP_BYTES + 1)
        if len(raw) > MAX_BACKUP_BYTES:
            raise ValueError
        text = raw.decode("utf-8-sig")
        srs = text.startswith("srs")
        if srs:
            text = decompress_srs(text[3:])
        data = parse_backup_json(text)
        if srs:
            return _srs_profile(data, srs_profile, uid)
        if srs_profile is not None or not (
            data.keys() & {"pulls", "nap", "hkrpg", "list"} or data.get("game") == "zzz"
            or (isinstance(data.get("state"), dict) and "profilesData" in data["state"])
        ):
            raise ValueError
        return data
    except SRSProfileRequired:
        raise
    except (OSError, ValueError, RecursionError):
        raise ValueError("손상되었거나 지원하지 않는 백업입니다. 암호화된 백업은 처리하지 않습니다.") from None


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


def gacha_instant(record: dict) -> str:
    raw = record["time"]
    stamp = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone(timedelta(minutes=record["offset_minutes"])))
    try:
        return stamp.astimezone(timezone.utc).isoformat()
    except OverflowError:
        raise ValueError("기록 시각의 범위를 확인해 주세요.") from None


def stardb_profile(data: dict, parsed: dict) -> dict | None:
    """판독한 젠존제 계정에 대응하는 StarDB 내보내기 원본만 선택한다."""
    info = data.get("info")
    if (parsed["game"] != "zzz" or "list" in data or "nap" not in data
            or not isinstance(info, dict) or info.get("version") not in ("v4.1", "4.1")
            or not isinstance(info.get("export_app"), str) or info["export_app"].lower() != "stardb"
            or not parsed["lang"] or any(row["count"] is None for row in parsed["records"])):
        return None
    profiles = [p for p in data["nap"] if str(p.get("uid")) == parsed["uid"]]
    if len(profiles) != 1 or type(profiles[0].get("timezone")) is not int:
        return None
    return profiles[0]


def is_zzz_time_shift(left: dict, right: dict) -> bool:
    """같은 계정·기록 ID의 두 출처를 UTC로 정규화한 뒤 관측된 시차만 구분한다."""
    rng, stardb = (left, right) if "timestamp_ms" in left else (right, left)
    if "timestamp_ms" not in rng or stardb.get("source") != "stardb":
        return False
    channel = ZZZ_RNG_CHANNELS.get(rng["banner_type"])
    site_type = stardb["banner_type"]
    return (
        rng.get("manual") is False
        and channel is not None and channel == ZZZ_RNG_CHANNELS.get(site_type, site_type)
        and rng["item_id"] is not None and rng["item_id"] == stardb["item_id"]
        and rng["rank"] is not None and rng["rank"] == stardb["rank"]
        and stardb["count"] == "1"
        and datetime.fromisoformat(stardb["time"]) - datetime.fromisoformat(rng["time"]) == timedelta(hours=8)
    )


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


def _srs_profile(data: dict, key: str | None, uid: str | None) -> dict:
    profiles = data.get("profiles")
    payload = data.get("data")
    stores = payload.get("stores") if isinstance(payload, dict) else None
    if not isinstance(profiles, dict) or not isinstance(stores, dict):
        raise ValueError
    keys = tuple(
        k for k, profile in profiles.items()
        if k.isascii() and k.isdecimal() and isinstance(profile, dict)
        and isinstance(stores.get(f"{k}_warp-v2"), dict)
    )
    if not keys:
        raise ValueError
    if key is None:
        raise SRSProfileRequired(keys)
    if key not in keys:
        raise ValueError
    owner = _digits(uid)
    store = stores[f"{key}_warp-v2"]
    profile = {"uid": owner, "timezone": 0, "list": []}
    # 명시된 대상과 다른 증거가 있으면 사용자 지정값으로 덮어쓰지 않는다.
    for source in (data, payload, profiles[key], store):
        for name in ("playerId", "uid", "bindUid"):
            if name in source and _owner(source[name]) != owner:
                raise ValueError
        for name in ("server", "region"):
            if name in source:
                server = _text(source[name])
                if profile.setdefault("server", server) != server:
                    raise ValueError
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    for name, rows in store.items():
        if not name.startswith("items_"):
            continue
        category = _digits(name[6:])
        for row in _objects(rows):
            stamp = row.get("timestamp")
            if type(stamp) is not int or not 10**12 <= stamp < 10**13:
                raise ValueError
            instant = epoch + timedelta(milliseconds=stamp)
            profile["list"].append({
                "id": _digits(row.get("uid")),
                "gacha_type": category,
                "gacha_id": _digits(row.get("gachaId")),
                "item_id": _digits(row.get("itemId")),
                "rank_type": _digits(row.get("rarity"), optional=True),
                "time": instant.isoformat(timespec="milliseconds"),
            })
    if not profile["list"]:
        raise ValueError
    return {"hkrpg": [profile]}


def rng_store(data: dict, server: str, uid: str) -> dict:
    """rng.moe의 bindUid와 region이 선택 계정에 일치하는 유일한 저장소를 찾는다."""
    if (not isinstance(data, dict) or data.get("game") != "zzz"
            or type(data.get("version")) is not int or data["version"] != 1
            or any(k in data for k in ("nap", "hkrpg", "list", "pulls"))):
        raise ValueError("지원하지 않는 rng.moe 백업 형식입니다.")
    _check_owner(data, server, uid)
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
    if not isinstance(store["items"], dict):
        raise ValueError("rng.moe 배너 목록이 올바르지 않습니다.")
    return store


def _rng_records(store: dict) -> list[dict]:
    """프로필의 bindUid와 달리 각 행의 uid는 개별 획득 기록을 식별한다."""
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    records = []
    seen = set()
    for category, rows in store["items"].items():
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


def _gfl2_records(data: dict, server: str, uid: str) -> list[dict]:
    """발주 유형별 응답 순서를 복구하고 같은 시각 안에서만 획득 순번을 매긴다."""
    if data.keys() != {"server", "uid", "pulls"} or data["server"] != server or data["uid"] != uid:
        raise ValueError("소녀전선2 발주 계정과 서버를 확인하세요.")
    fields = GFL2_PULL_FIELDS - {"poolId"}
    pools: dict[int, dict[int, dict]] = {}
    for row in _objects(data["pulls"]):
        if row.keys() - {"poolId"} != fields:
            raise ValueError("소녀전선2 발주 항목을 확인하세요.")
        category, order = row["poolType"], row["raw_order"]
        if type(category) is not int or category < 1 or type(order) is not int or order < 0:
            raise ValueError("발주 유형과 응답 순번을 확인하세요.")
        pool = pools.setdefault(category, {})
        if order in pool:
            raise ValueError("발주 응답 순번이 중복되었습니다.")
        item_id = _digits(_text(row["itemId"]))
        pool_id = _digits(row.get("poolId"), optional=True)
        if not item_id.strip("0") or (pool_id is not None and not pool_id.strip("0")):
            raise ValueError("발주 품목과 회차 번호를 확인하세요.")
        rank = row["rarity"]
        if rank is not None and (type(rank) is not int or rank not in (3, 4, 5)):
            raise ValueError("발주 품목 등급을 확인하세요.")
        stamp = _text(row["time"])
        if _offset_minutes(stamp, None) is None:
            raise ValueError("발주 시각에는 시간대가 필요합니다.")
        pool[order] = {
            "banner_type": str(category), "banner_id": pool_id, "record_id": None,
            "item_id": item_id, "name": _text(row["name"]) if row["name"] is not None else None,
            "rank": str(rank) if rank is not None else None, "count": None,
            "time": gacha_instant({"time": stamp}), "offset_minutes": 0,
        }

    records = []
    for pool in pools.values():
        if len(pool) != max(pool) + 1:
            raise ValueError("발주 응답 순번이 누락되었습니다.")
        orders = range(len(pool))
        # 동일 시각만 있는 응답은 최신순으로 약속한다. DB 안에서는 과거순을 유지한다.
        if pool[0]["time"] >= pool[len(pool) - 1]["time"]:
            orders = orders[::-1]
        previous, group = None, 0
        for order in orders:
            record = pool[order]
            if previous is not None and record["time"] < previous:
                raise ValueError("발주 시각과 응답 순번이 맞지 않습니다.")
            group = group + 1 if record["time"] == previous else 1
            record.update(group=group, is_sorted=True)
            records.append(record)
            previous = record["time"]
    return sorted(records, key=lambda record: record["time"])


def check_history_owner(*, game: str, server: str, uid: str) -> None:
    _text(server)
    _text(uid)
    if game not in ("wuwa", "zzz", "hsr", "gfl2"):
        raise ValueError("지원하지 않는 게임입니다.")


def read_history(data: dict, *, game: str, server: str, uid: str, collecting: bool = False) -> dict:
    """입력 전체가 선택과 일치할 때만 반환한다. 서버가 생략되면 검증 여부를 구분한다."""
    check_history_owner(game=game, server=server, uid=uid)
    if not isinstance(data, dict) or data.get("game", game) != game:
        raise ValueError("지원하지 않는 게임 또는 입력 형식입니다.")
    if game == "gfl2":
        if not collecting:
            _check_owner(data, server, uid)
        return {
            "format": "gfl2" if collecting else "exilium", "game": game, "server": server, "uid": uid,
            "lang": None, "server_verified": True,
            "records": _gfl2_records(data, server, uid) if collecting else exilium_records(data, server, uid),
        }
    if "data" in data:
        if game != "zzz":
            raise ValueError("지원하지 않는 rng.moe 백업 형식입니다.")
        return {
            "format": "rng.moe",
            "game": game,
            "server": server,
            "uid": uid,
            "lang": None,
            "server_verified": True,
            "records": _rng_records(rng_store(data, server, uid)),
        }
    _check_owner(data, server, uid)
    profile = data
    raw_page = False
    lang = None
    if game == "wuwa":
        if "playerId" not in data or data.keys() & {"nap", "hkrpg", "list"}:
            raise ValueError("명조 계정과 기록이 필요합니다.")
        rows = _objects(data.get("pulls"))
        zone = None
    else:
        raw_page = "list" in data
        section = "nap" if game == "zzz" else "hkrpg"
        if "pulls" in data or (raw_page and (game != "zzz" or data.keys() & {"nap", "hkrpg"})):
            raise ValueError("게임과 입력 형식이 다릅니다.")
        if raw_page:
            zone = data.get("region_time_zone")
        else:
            matches = [
                entry for entry in _objects(data.get(section))
                if _owner(entry.get("uid")) == uid and ("server" not in entry or entry["server"] == server)
            ]
            if len(matches) != 1:
                raise ValueError("선택한 게임 프로필을 특정할 수 없습니다.")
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
        if game == "hsr" and "gacha_id" not in row:
            raise ValueError("스타레일 워프 배너 ID가 없습니다.")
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
