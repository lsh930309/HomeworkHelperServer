"""명조 뽑기 전용 백업에 호스트의 온전한 누락 묶음만 보충한다."""
from __future__ import annotations

from copy import deepcopy

from src.core.gacha_history import check_history_owner, gacha_instant, read_history


def check_wuwatracker(data: dict, *, game: str, server: str, uid: str) -> None:
    """호스트 조회 전 파일 종류와 최상위 계정을 확인한다. 획득 행은 대조 시 한 번 판독한다."""
    check_history_owner(game=game, server=server, uid=uid)
    if (game != "wuwa" or not isinstance(data, dict) or data.get("game", game) != game
            or data.keys() & {"profile", "profiles", "accounts", "data", "nap", "hkrpg", "list"}
            or not isinstance(data.get("pulls"), list)
            or any(not isinstance(data.get(k), str) or not data[k].strip()
                   for k in ("siteVersion", "version", "date", "playerId"))):
        raise ValueError("WuWa Tracker 뽑기 전용 백업이 필요합니다.")
    if data["playerId"] != uid or str(data.get("uid", uid)) != uid or data.get("server", server) != server:
        raise ValueError("선택한 명조 계정 또는 서버와 다릅니다.")


def _positive_number(value):
    return (isinstance(value, str) and value.isascii() and value.isdecimal()
            and not value.startswith("0") and len(value) <= 16 and int(value) <= 2**53 - 1)


def _groups(records, reasons, *, original=False):
    groups = {}
    previous = None
    for row in records:
        if not _positive_number(row.get("banner_type")):
            reasons.add("unknown_banner")
            continue
        if row.get("offset_minutes") is None:
            reasons.add("missing_timezone")
            continue
        instant = gacha_instant(row)
        if "." in instant:
            reasons.add("precision_loss")
            continue
        # 키를 내림차순으로 나열하면 배너 번호는 오름차순, 배너 안의 시각은 최신순이다.
        key = -int(row["banner_type"]), instant
        if original and previous is not None and key > previous:
            reasons.add("wuwa_order")
        previous = key
        groups.setdefault(key, []).append(row)
    return groups


def _issue(batch, *, adding):
    if len(batch) not in (1, 10) or (len(batch) == 1 and batch[0].get("group") not in (None, 0, 1)):
        return "incomplete_group"
    for index, row in enumerate(batch):
        if row.get("item_id") is None:
            return "missing_item"
        if not _positive_number(row["item_id"]):
            return "invalid_id"
        if row.get("count") not in (None, "1"):
            return "invalid_count"
        if row.get("rank") not in ("3", "4", "5") or not isinstance(row.get("name"), str) or not row["name"].strip():
            return "unknown_item"
        if len(batch) == 10:
            if row.get("is_sorted") is True:
                if row.get("group") != 10 - index:
                    return "conflict"
            elif adding:
                return "wuwa_order"
    return None


def _pull(row, instant, position):
    # 기존 백업에서 읽었던 UTC 표기는 보존하고 게임 서버 시각만 UTC 초로 바꾼다.
    raw = row["time"]
    utc = instant.removesuffix("+00:00") + "Z"
    stamp = raw if raw in (instant, utc) else utc
    return {
        "cardPoolType": int(row["banner_type"]), "resourceId": int(row["item_id"]),
        "qualityLevel": int(row["rank"]), "name": row["name"], "time": stamp,
        "group": position, "isSorted": True,
    }


def prepare_wuwatracker(history: dict, data: dict, *, confirm_server=False) -> tuple[dict, dict | None]:
    """획득 횟수와 원본 순서를 보존하며 보류가 남으면 사본을 만들지 않는다."""
    if not isinstance(history, dict) or type(confirm_server) is not bool:
        raise ValueError("명조 계정과 서버 확인 값을 확인하세요.")
    owner = {k: history.get(k) for k in ("game", "server", "uid")}
    check_wuwatracker(data, **owner)
    parsed = read_history(data, **owner)
    records = history.get("records")
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        raise ValueError("호스트 기록 목록을 확인하세요.")
    total = len(records)
    if not parsed["server_verified"] and not confirm_server:
        return {"total": total, "matched": 0, "ready": 0, "held": total, "reasons": ["server_unconfirmed"]}, None

    reasons = set()
    original = _groups(parsed["records"], reasons, original=True)
    local = _groups(records, reasons)
    additions = {}
    matched = 0
    for key in original.keys() | local.keys():
        batch = local.get(key)
        existing = original.get(key)
        if existing is not None:
            issue = _issue(existing, adding=False)
            if issue:
                reasons.add(issue)
                continue
        if batch is None:
            continue
        issue = _issue(batch, adding=existing is None)
        if issue:
            reasons.add(issue)
        elif existing is None:
            additions[key] = [_pull(row, key[1], len(batch) - i) for i, row in enumerate(batch)]
        elif len(existing) != len(batch) or any(
            a["item_id"] != b["item_id"] or a["rank"] != b["rank"]
            for a, b in zip(batch, existing)
        ):
            reasons.add("conflict")
        else:
            matched += len(batch)

    ready = 0 if reasons else total - matched
    summary = {"total": total, "matched": matched, "ready": ready, "held": total - matched - ready,
               "reasons": sorted(reasons)}
    if not ready:
        return summary, None
    merged = deepcopy(data)
    # 원본 배열은 재구성하지 않고 묶음 경계에서만 끊어 부가 필드를 그대로 둔다.
    pulls = iter(merged["pulls"])
    for key, batch in original.items():
        additions[key] = [next(pulls) for _ in batch]
    merged["pulls"] = [row for key in sorted(additions, reverse=True) for row in additions[key]]
    return summary, merged
