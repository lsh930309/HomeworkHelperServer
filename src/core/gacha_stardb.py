"""StarDB가 내보낸 젠존제 이력과 로컬 이력을 대조한다. 외부 요청이나 저장은 하지 않는다."""

from datetime import datetime, timedelta, timezone

from src.core.gacha_history import gacha_instant, read_history


_RNG_CHANNELS = {"1001": "1", "2001": "2", "3001": "3", "5001": "5", "12001": "102", "13001": "103"}
_COUNTERS = ("imported", "unchanged", "skipped_uids", "skipped_records")


def _snapshot(history, data):
    uid = history["uid"]
    if (history["game"] != "zzz" or not isinstance(uid, str) or not uid.isascii()
            or not uid.isdecimal() or uid.startswith("0") or len(uid) > 10 or int(uid) > 2**31 - 1):
        raise ValueError("젠레스 존 제로 계정을 확인하세요.")
    if (not isinstance(data, dict) or not isinstance(data.get("info"), dict)
            or data["info"].get("version") not in ("v4.1", "4.1") or "nap" not in data):
        raise ValueError("StarDB의 UIGF 4.1 신호 검색 내보내기 자료가 필요합니다.")
    parsed = read_history(data, game="zzz", server=history["server"], uid=uid)
    # 다른 게임과 다른 UID는 제외한다. 같은 UID가 여러 프로필에 있으면 임의로 고르지 않는다.
    profiles = [p for p in data["nap"] if str(p.get("uid")) == uid]
    if len(profiles) != 1 or not parsed["lang"] or type(profiles[0].get("timezone")) is not int:
        raise ValueError("StarDB 계정의 언어와 시간대를 확인하세요.")
    rows = {row["record_id"]: row for row in parsed["records"]}
    if len(rows) != len(parsed["records"]) or any(row["count"] is None for row in rows.values()):
        raise ValueError("StarDB의 기록 ID 또는 수량을 확인하세요.")
    return profiles[0], rows, parsed["server_verified"]


def _matches(row, channel, remote):
    # rng.moe의 회차 번호는 UIGF의 gacha_id와 직접 비교할 수 없다.
    banner_id = None if "timestamp_ms" in row else row.get("banner_id")
    return (remote["banner_type"] == channel and remote["item_id"] == row["item_id"]
            and gacha_instant(remote) == gacha_instant(row)
            and (row.get("count") is None or row["count"] == remote["count"])
            and (not banner_id or not remote["banner_id"] or banner_id == remote["banner_id"]))


def prepare_stardb(history: dict, data: dict, *, confirm_server=False) -> tuple[dict, dict | None]:
    """최초 대조한 단일 프로필의 신규 후보만 만든다. 호출자는 요약만 사용자에게 노출한다."""
    profile, remote, verified = _snapshot(history, data)
    if type(confirm_server) is not bool:
        raise ValueError("서버 확인 값이 올바르지 않습니다.")
    records = history["records"]
    total = len(records)
    if not verified and not confirm_server:
        return {"total": total, "matched": 0, "ready": 0, "held": total, "reasons": ["server_unconfirmed"]}, None

    zone = timezone(timedelta(hours=profile["timezone"]))
    reasons = set()
    seen = set()
    matched = 0
    pending = []
    for row in records:
        key = row["record_id"]
        if key in seen:
            raise ValueError("로컬 기록 ID가 중복됩니다.")
        seen.add(key)
        channel = row["banner_type"]
        if "timestamp_ms" in row:
            channel = _RNG_CHANNELS.get(channel)
        if channel not in _RNG_CHANNELS.values():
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

        # StarDB는 배너별 첫 중복에서 중단한다. 기존 행은 빼고 새 행의 필수 정보만 점검한다.
        try:
            stamp = datetime.fromisoformat(gacha_instant(row)).astimezone(zone).replace(tzinfo=None)
        except OverflowError:
            raise ValueError("기록 시각의 범위를 확인해 주세요.") from None
        held = set()
        if row.get("manual"):
            held.add("manual")
        if not row.get("lang"):
            held.add("missing_lang")
        elif row["lang"] != profile["lang"]:
            held.add("language_mismatch")
        if not row.get("count") or not row["count"].strip("0"):
            held.add("missing_count")
        if stamp.microsecond:
            held.add("precision_loss")
        if held:
            reasons.update(held)
            continue
        item = {"id": key, "item_id": row["item_id"], "gacha_type": channel, "count": row["count"],
                "time": stamp.isoformat(sep=" ", timespec="seconds")}
        for source, field in (("banner_id", "gacha_id"), ("rank", "rank_type"), ("name", "name")):
            if row.get(source) is not None:
                item[field] = row[source]
        pending.append(item)

    ready = len(pending)
    summary = {"total": total, "matched": matched, "ready": ready, "held": total - matched - ready,
               "reasons": sorted(reasons)}
    if not pending:
        return summary, None
    pending.sort(key=lambda row: (row["time"], len(row["id"].lstrip("0")), row["id"].lstrip("0")), reverse=True)
    return summary, {"nap": [{"uid": int(history["uid"]), "timezone": profile["timezone"],
                              "lang": profile["lang"], "list": pending}]}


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
        profile, remote, verified = _snapshot(history, after)
        if not (verified or confirm_server) or profile["timezone"] != candidates["nap"][0]["timezone"]:
            return result
        rows = read_history(candidates, game="zzz", server=history["server"], uid=history["uid"])["records"]
        confirmed = sum(row["record_id"] in remote and _matches(row, row["banner_type"], remote[row["record_id"]])
                        for row in rows)
    except ValueError:
        return result
    if confirmed:
        result["confirmed"] = confirmed
        result["remaining"] -= confirmed
        result["status"] = "partial" if result["remaining"] else "confirmed"
    return result
