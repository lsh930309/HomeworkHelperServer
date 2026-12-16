"""EXILIUM의 판독 가능한 전체 백업에서 선택한 한 계정의 발주만 다룬다."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import re


_DERIVED = ("pull_number", "pity4", "pity5", "isFirstGuarantee")


def _number(value) -> str:
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise ValueError("EXILIUM의 숫자 필드를 확인하세요.")
    return value


def _profiles(data: dict) -> dict:
    state = data.get("state") if isinstance(data, dict) else None
    profiles = state.get("profilesData") if isinstance(state, dict) else None
    if (not isinstance(profiles, dict) or data.get("game", "gfl2") != "gfl2"
            or type(data.get("version", 1)) is not int or data.get("version", 1) != 1
            or data.keys() & {"data", "nap", "hkrpg", "list", "pulls"}):
        raise ValueError("EXILIUM 프로필 백업이 필요합니다.")
    owners = {}
    for key, profile in profiles.items():
        pulls = profile.get("pulls", {}) if isinstance(profile, dict) else None
        if not isinstance(pulls, dict):
            raise ValueError("발주 목록을 확인하세요.")
        owner = None
        for category, rows in pulls.items():
            if not isinstance(rows, list):
                raise ValueError("발주 목록을 확인하세요.")
            for row in rows:
                if not isinstance(row, dict) or _number(row.get("type_id")) != category:
                    raise ValueError("발주 유형이 일치하지 않습니다.")
                server, uid = row.get("server"), _number(row.get("uid"))
                if not isinstance(server, str) or not re.fullmatch(r"[a-z][a-z0-9]{0,15}(?:-[a-z0-9]{1,12})?", server):
                    raise ValueError("발주 서버를 확인하세요.")
                if owner is not None and owner != (server, uid):
                    raise ValueError("프로필에 다른 계정의 기록이 섞여 있습니다.")
                owner = server, uid
        if owner is not None:
            server, uid = owner
            meta = profile.get("profile", {})
            if (owner in owners or not isinstance(meta, dict) or meta.get("id", key) != key
                    or any(p.get("server", server) != server or _number(p.get("uid", uid)) != uid
                           for p in (profile, meta))):
                raise ValueError("EXILIUM 계정을 특정할 수 없습니다.")
            owners[owner] = key
    if not owners:
        raise ValueError("계정을 확인할 발주 기록이 없습니다.")
    return owners


def exilium_owners(data: dict) -> list[tuple[str, str]]:
    return list(_profiles(data))


def _selected(data: dict, server: str, uid: str) -> tuple[str, dict]:
    key = _profiles(data).get((server, uid))
    if key is None or data.get("server", server) != server or _number(data.get("uid", uid)) != uid:
        raise ValueError("선택한 서버와 계정의 EXILIUM 프로필이 없습니다.")
    return key, data["state"]["profilesData"][key]["pulls"]


def _record(row: dict) -> dict:
    stamp = row.get("time")
    if type(stamp) is not int or not 10**9 <= stamp < 10**10:
        raise ValueError("EXILIUM 발주 시각을 확인하세요.")
    if any(type(row.get(k)) is not int or not 0 < row[k] < 2**53 for k in ("item", "pool_id", "type_id")):
        raise ValueError("EXILIUM 품목과 발주 번호를 확인하세요.")
    if type(row.get("rarity")) is not int or row["rarity"] not in (3, 4, 5):
        raise ValueError("EXILIUM 품목 등급을 확인하세요.")
    record = {
        "banner_type": str(row["type_id"]), "banner_id": str(row["pool_id"]),
        "item_id": str(row["item"]), "rank": str(row["rarity"]), "name": None, "record_id": None,
        "time": datetime.fromtimestamp(stamp, timezone.utc).isoformat(), "offset_minutes": 0, "count": None,
    }
    # 복원할 때 필요한 사이트 계산값만 남긴다. 프로필과 임의 필드는 저장하지 않는다.
    for field in _DERIVED:
        if field in row:
            value = row[field]
            if field == "isFirstGuarantee":
                if type(value) is not bool:
                    raise ValueError("EXILIUM 보장 정보를 확인하세요.")
            elif type(value) is not int or value < 1:
                raise ValueError("EXILIUM 발주 순번과 스택을 확인하세요.")
            record[field] = value
    if "wonStatus" in row:
        if row["wonStatus"] not in ("win", "lose", "guarantee", None):
            raise ValueError("EXILIUM 획득 결과를 확인하세요.")
        record["wonStatus"] = row["wonStatus"]
    return record


def exilium_records(data: dict, server: str, uid: str) -> list[dict]:
    _, pulls = _selected(data, server, uid)
    return [_record(row) for rows in pulls.values() for row in rows]


def exilium_identity(record: dict) -> tuple:
    # 유형과 시각이 같은 묶음 안에서만 비교한다. 과거 기록 추가로 바뀐 통계는 제외한다.
    return record["banner_id"], record["item_id"], record["rank"]


def _stats(rows: list[dict]) -> dict:
    stats = {"totalPulls": len(rows)}
    for rank in (4, 5):
        wins = [row for row in rows if row["rarity"] == rank]
        stats[f"pullCount{rank}"] = len(wins)
        stats[f"avgPity{rank}"] = sum(row[f"pity{rank}"] for row in wins) / len(wins) if wins else 0
        stats[f"rateupWins{rank}"] = sum(row.get("wonStatus") == "win" for row in wins)
    return stats


def _pull(record: dict, server: str, uid: str) -> dict:
    return {
        "server": server, "uid": uid, "type_id": int(record["banner_type"]),
        "pool_id": int(record["banner_id"]), "item": int(record["item_id"]),
        "time": int(datetime.fromisoformat(record["time"]).timestamp()), "rarity": int(record["rank"]),
        **{key: record[key] for key in (*_DERIVED, "wonStatus") if key in record},
    }


def _continuous(category: str, rows: list[dict]) -> bool:
    """복원 시 사이트가 다시 계산하지 않는 원본 순번과 스택을 대조한다."""
    stacks = {}
    for i, row in enumerate(rows, 1):
        pool = row["pool_id"] if category in ("6", "7") else None
        pity4, pity5 = stacks.get(pool, (1, 1))
        if (row.get("pull_number") != i or row.get("pity4") != pity4 or row.get("pity5") != pity5
                or "isFirstGuarantee" not in row):
            return False
        rank = row["rarity"]
        stacks[pool] = (1 if rank >= 4 else pity4 + 1, 1 if rank == 5 else pity5 + 1)
    return True


def prepare_exilium(history: dict, data: dict) -> tuple[dict, dict | None]:
    """기존 백업의 선택한 계정만 보완한다. 한 묶음이라도 충돌하면 사본을 만들지 않는다."""
    if not isinstance(history, dict) or history.get("game") != "gfl2" or not isinstance(history.get("records"), list):
        raise ValueError("호스트의 소녀전선2 기록을 확인하세요.")
    server, uid = history.get("server"), history.get("uid")
    key, pulls = _selected(data, server, uid)
    stored = {}
    for record in history["records"]:
        stored.setdefault(record["banner_type"], {}).setdefault(record["time"], []).append(record)

    reasons = set()
    matched = 0
    updated = {}
    for category, groups in stored.items():
        original = pulls.get(category, [])
        existing = {}
        for row in original:
            parsed = _record(row)
            existing.setdefault(parsed["time"], []).append(exilium_identity(parsed))
        last = max(existing, default="")
        additions = []
        for instant, batch in sorted(groups.items()):
            if instant in existing:
                if existing[instant] != [exilium_identity(record) for record in batch]:
                    reasons.add("conflict")
                else:
                    matched += len(batch)
            # 직접 수집한 묶음 순번으로는 사이트의 누적 번호·스택·보장 여부를 대신할 수 없다.
            elif instant < last or any(
                record.get(field) is None for record in batch for field in ("banner_id", "rank", *_DERIVED)
            ):
                reasons.add("exilium_order")
            else:
                additions.extend(_pull(record, server, uid) for record in batch)
        if additions:
            combined = original + additions
            if (any(a["time"] > b["time"] for a, b in zip(original, original[1:]))
                    or not _continuous(category, combined)):
                reasons.add("exilium_order")
            else:
                updated[category] = combined

    total = len(history["records"])
    ready = 0 if reasons else total - matched
    summary = {"total": total, "matched": matched, "ready": ready, "held": total - matched - ready,
               "reasons": sorted(reasons)}
    if not ready:
        return summary, None
    merged = deepcopy(data)
    profile = merged["state"]["profilesData"][key]
    stats = profile.setdefault("stats", {})
    if not isinstance(stats, dict):
        raise ValueError("EXILIUM 발주 통계 형식을 확인하세요.")
    for category, rows in updated.items():
        target = profile["pulls"].setdefault(category, [])
        target.extend(rows[len(target):])
        by_pool = {}
        for row in rows:
            by_pool.setdefault(str(row["pool_id"]), []).append(row)
        by_pool[category] = rows
        for index, batch in by_pool.items():
            entry = stats.setdefault(index, {})
            if not isinstance(entry, dict):
                raise ValueError("EXILIUM 발주별 통계를 확인하세요.")
            entry.update(_stats(batch))
    return summary, merged
