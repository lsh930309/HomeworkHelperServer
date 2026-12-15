"""StarDB용 젠존제 과거 기록을 만들고 대조한다. 외부 요청이나 저장은 하지 않는다."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from src.core.gacha_catalog import read_catalog_item
from src.core.gacha_history import gacha_instant, read_history
from src.core.gacha_zzz_items import ZZZ_ITEMS


# StarDB는 UIGF 기본 4종 외에 복각 2종과 이전 코드도 받아들인다.
_CHANNELS = {"1001": "1", "2001": "2", "3001": "3", "5001": "5", "12001": "102", "13001": "103"}
_APP = "HomeworkHelperServer"
_KINDS = {"Agents", "W-Engines", "Bangboo"}
_LANGUAGES = {"de-de", "en-us", "es-es", "fr-fr", "id-id", "it-it", "ja-jp", "ko-kr",
              "pt-pt", "ru-ru", "th-th", "tr-tr", "vi-vn", "zh-cn", "zh-tw"}
_COUNTERS = ("imported", "unchanged", "skipped_uids", "skipped_records")


def _snapshot(history, data, *, submitted=False):
    uid = history["uid"]
    if (history["game"] != "zzz" or not isinstance(uid, str) or not uid.isascii()
            or not uid.isdecimal() or uid.startswith("0") or len(uid) > 10 or int(uid) > 2**31 - 1):
        raise ValueError("젠레스 존 제로 계정을 확인하세요.")
    if (not isinstance(data, dict) or not isinstance(data.get("info"), dict)
            or data["info"].get("version") not in ("v4.1", "4.1") or not isinstance(data.get("nap"), list)
            or not isinstance(data["info"].get("export_app"), str)):
        raise ValueError("StarDB의 UIGF 4.1 신호 검색 내보내기 자료가 필요합니다.")
    app = data["info"]["export_app"]
    if submitted:
        if app != _APP or data.keys() != {"info", "nap"} or len(data["nap"]) != 1:
            raise ValueError("호스트에서 만든 단일 계정 제출 파일이 필요합니다.")
    elif app.lower() != "stardb":
        raise ValueError("StarDB에서 내려받은 파일이 필요합니다.")
    parsed = read_history(data, game="zzz", server=history["server"], uid=uid)
    # 다른 게임과 다른 UID는 제외한다. 같은 UID가 여러 프로필에 있으면 임의로 고르지 않는다.
    profiles = [p for p in data["nap"] if str(p.get("uid")) == uid]
    if len(profiles) != 1 or type(profiles[0].get("timezone")) is not int:
        raise ValueError("StarDB 계정의 언어와 시간대를 확인하세요.")
    rows = {}
    for row, raw in zip(parsed["records"], profiles[0]["list"], strict=True):
        kind = raw.get("item_type")
        if kind is not None and not isinstance(kind, str):
            raise ValueError("품목 유형을 확인하세요.")
        row["item_type"] = "Agents" if kind == "Character" else kind
        row["banner_type"] = _CHANNELS.get(row["banner_type"], row["banner_type"])
        if row["record_id"] in rows:
            raise ValueError("기록 ID가 중복됩니다.")
        rows[row["record_id"]] = row
    if submitted:
        if not rows or any(row["item_type"] not in _KINDS or row["banner_type"] not in _CHANNELS.values()
                           for row in rows.values()):
            raise ValueError("호스트에서 만든 제출 파일을 확인하세요.")
    elif not parsed["lang"] or any(row["count"] is None for row in rows.values()):
        raise ValueError("StarDB의 언어와 수량을 확인하세요.")
    return profiles[0], rows, parsed["server_verified"]


def _matches(row, channel, remote):
    # rng.moe의 회차 번호는 UIGF의 gacha_id와 직접 비교할 수 없다.
    banner_id = None if "timestamp_ms" in row else row.get("banner_id")
    return (remote["banner_type"] == channel and remote["item_id"] == row["item_id"]
            and gacha_instant(remote) == gacha_instant(row)
            and (not row.get("item_type") or not remote.get("item_type") or row["item_type"] == remote["item_type"])
            and (row.get("rank") is None or remote["rank"] is None or row["rank"] == remote["rank"])
            and (row.get("count") is None or row["count"] == remote["count"])
            and (not banner_id or not remote["banner_id"] or banner_id == remote["banner_id"]))


def _numeric_id(value, maximum):
    return (isinstance(value, str) and value.isascii() and value.isdecimal() and not value.startswith("0")
            and len(value) <= len(str(maximum)) and int(value) <= maximum)


def _item_kind(item_id, evidence):
    """동일 품목에 대해 내장 자료, 로컬 도감과 사이트 기록의 유형·등급이 일치해야 한다."""
    kinds, ranks = evidence
    if item_id in ZZZ_ITEMS:
        kind, rank = ZZZ_ITEMS[item_id]
        kinds.add(kind)
        ranks.add(rank)
    cached = read_catalog_item("zzz", item_id)
    if cached:
        kinds.add({"character": "Agents", "weapon": "W-Engines"}[cached["kind"]])
        ranks.add(cached["rank"])
    if len(kinds) != 1 or len(ranks) > 1:
        return None
    return next(iter(kinds))


def prepare_stardb(history: dict, data: dict, *, confirm_server=False) -> tuple[dict, dict | None]:
    """한 계정에서 배너별로 사이트의 최초 기록보다 앞선 자료만 보충한다."""
    profile, remote, verified = _snapshot(history, data)
    if type(confirm_server) is not bool:
        raise ValueError("서버 확인 값이 올바르지 않습니다.")
    records = history["records"]
    total = len(records)
    if not verified and not confirm_server:
        return {"total": total, "matched": 0, "ready": 0, "held": total, "reasons": ["server_unconfirmed"]}, None

    zone = timezone(timedelta(hours=profile["timezone"]))
    earliest = {}
    evidence = defaultdict(lambda: (set(), set()))
    for row in remote.values():
        channel = row["banner_type"]
        instant = datetime.fromisoformat(gacha_instant(row))
        earliest[channel] = min(earliest.get(channel, instant), instant)
        kinds, ranks = evidence[row["item_id"]]
        if row["item_type"] in _KINDS:
            kinds.add(row["item_type"])
        if row["rank"]:
            ranks.add(row["rank"])
    resolved = {}
    reasons = set()
    seen = set()
    matched = 0
    pending = []
    include_language = False
    for row in records:
        key = row["record_id"]
        if key in seen:
            raise ValueError("로컬 기록 ID가 중복됩니다.")
        seen.add(key)
        channel = _CHANNELS.get(row["banner_type"], row["banner_type"])
        if channel not in _CHANNELS.values():
            reasons.add("unknown_banner")
            continue
        if row.get("offset_minutes") is None:
            reasons.add("missing_timezone")
            continue
        if key in remote:
            if _matches(row, channel, remote[key]):
                matched += 1
            else:
                reasons.add("conflict")
            continue

        # 일반 계정은 사이트의 가장 오래된 기록과 같은 시각부터 해당 배너의 처리가 중단된다.
        try:
            instant = datetime.fromisoformat(gacha_instant(row))
            stamp = instant.astimezone(zone).replace(tzinfo=None)
        except OverflowError:
            raise ValueError("기록 시각의 범위를 확인해 주세요.") from None
        held = set()
        if row.get("manual"):
            held.add("manual")
        if channel in earliest and instant >= earliest[channel]:
            held.add("not_older")
        item_id = row["item_id"]
        if not _numeric_id(key, 2**63 - 1) or not _numeric_id(item_id, 2**31 - 1):
            held.add("invalid_id")
        # StarDB는 입력 수량을 읽지 않고 재내보내기에서 항상 "1"을 기록한다.
        if row.get("count") not in (None, "1"):
            held.add("invalid_count")
        if stamp.microsecond:
            held.add("precision_loss")
        if held:
            reasons.update(held)
            continue
        if item_id not in resolved:
            resolved[item_id] = _item_kind(item_id, evidence[item_id])
        kind = resolved[item_id]
        ranks = evidence[item_id][1]
        if (kind not in ("W-Engines", "Bangboo" if channel == "5" else "Agents")
                or (ranks and row.get("rank") and row["rank"] not in ranks)):
            reasons.add("unknown_item")
            continue
        item = {"id": key, "item_id": item_id, "gacha_type": channel, "item_type": kind,
                "time": stamp.isoformat(sep=" ", timespec="seconds")}
        if row.get("count") is not None:
            item["count"] = row["count"]
        if row.get("rank"):
            item["rank_type"] = row["rank"]
        if "timestamp_ms" not in row and row.get("banner_id"):
            item["gacha_id"] = row["banner_id"]
        if row.get("lang") == profile["lang"] and profile["lang"] in _LANGUAGES:
            include_language = True
            if row.get("name"):
                item["name"] = row["name"]
        pending.append(item)

    ready = len(pending)
    summary = {"total": total, "matched": matched, "ready": ready, "held": total - matched - ready,
               "reasons": sorted(reasons)}
    if not pending:
        return summary, None
    pending.sort(key=lambda row: (row["time"], int(row["id"])))
    nap = {"uid": int(history["uid"]), "timezone": profile["timezone"], "list": pending}
    if include_language:
        nap["lang"] = profile["lang"]
    return summary, {"nap": [nap]}


def stardb_submission(candidates):
    # 소스 실행에는 신뢰할 수 있는 설치 버전 정보가 없다.
    return {"info": {"version": "v4.1", "export_app": _APP, "export_app_version": "dev",
                     "export_timestamp": int(datetime.now(timezone.utc).timestamp())}, **candidates}


def verify_stardb_export(owner, submitted, after, *, confirm_server=False):
    """제출 시점의 한 계정만 기준으로 삼는다. 그 뒤 수집한 이력은 읽지 않는다."""
    profile, rows, _ = _snapshot(owner, submitted, submitted=True)
    site, remote, verified = _snapshot(owner, after)
    if (type(confirm_server) is not bool or not (verified or confirm_server)
            or site["timezone"] != profile["timezone"]):
        raise ValueError("제출한 계정의 서버와 시간대를 확인하세요.")
    confirmed = sum(key in remote and _matches(row, row["banner_type"], remote[key])
                    for key, row in rows.items())
    remaining = len(rows) - confirmed
    status = "unverified" if not confirmed else "partial" if remaining else "confirmed"
    return {"status": status, "confirmed": confirmed, "remaining": remaining}


def _reported_counts(response):
    for game in ("hsr", "gi", "zzz"):
        section = response.get(game) if isinstance(response, dict) else None
        if not isinstance(section, dict) or any(
            type(section.get(key)) is not int or not 0 <= section[key] < 2**63 for key in _COUNTERS
        ):
            return None
    return {key: response["zzz"][key] for key in _COUNTERS}


def assess_stardb_result(history, data, status, response, *, after=None, confirm_server=False):
    """서버가 보고한 건수와 최초 후보 중 재조회로 직접 확인한 행을 분리한다."""
    summary, candidates = prepare_stardb(history, data, confirm_server=confirm_server)
    result = {"status": {400: "rejected", 403: "forbidden"}.get(status, "unverified"),
              "counts": _reported_counts(response) if status == 200 else None,
              "confirmed": 0, "remaining": summary["ready"]}
    if not candidates or after is None or status in (400, 403):
        return result
    try:
        result.update(verify_stardb_export(history, stardb_submission(candidates), after, confirm_server=confirm_server))
    except ValueError:
        return result
    return result
