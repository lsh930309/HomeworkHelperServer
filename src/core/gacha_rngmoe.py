"""최신 rng.moe 전체 백업의 선택 계정에 호스트의 누락분만 더한 사본을 만든다."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from src.core.gacha_history import (
    ZZZ_RNG_CHANNELS, ZZZ_RNG_POOLS, gacha_instant, is_zzz_time_shift, read_history, rng_store,
)


_OFFSETS = {"prod_gf_jp": 8, "prod_gf_sg": 8, "prod_gf_cn": 8, "prod_gf_eu": 1, "prod_gf_us": -5}
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MILLISECOND = timedelta(milliseconds=1)


def _digits(value):
    return isinstance(value, str) and value.isascii() and value.isdecimal() and not value.startswith("0")


def _pool(row):
    # rng.moe는 옛 번호만, StarDB는 옛 번호와 채널 번호 모두 사용한다.
    code = row["banner_type"]
    if code in ZZZ_RNG_CHANNELS:
        return code
    return None if "timestamp_ms" in row else ZZZ_RNG_POOLS.get(code)


def _order(row):
    # 숫자 문자열을 정밀도 손실 없이 비교한다. 출처마다 시각이 다를 수 있다.
    return len(row["uid"]), row["uid"]


def _issue(row):
    if row.get("manual"):
        return "manual"
    if _pool(row) is None:
        return "unknown_banner"
    if row.get("offset_minutes") is None:
        return "missing_timezone"
    if row.get("count") not in (None, "1"):
        return "invalid_count"
    if row.get("rank") not in ("2", "3", "4"):
        return "unknown_item"
    item = row["item_id"]
    if (not _digits(row["record_id"]) or not _digits(item)
            or len(item) > 16 or int(item) > 2**53 - 1):
        return "invalid_id"
    return None


def _compare(records, backup, reasons):
    """같은 계정의 ID로 먼저 대조한다. 공개 일정 조회에는 계정·기록을 넘기지 않는다."""
    original = {row["record_id"]: row for row in backup}
    seen = set()
    matched = shifted = 0
    additions = defaultdict(list)
    for row in records:
        key = row["record_id"]
        if key in seen:
            raise ValueError("호스트의 기록 ID가 중복됩니다.")
        seen.add(key)
        old = original.get(key)
        issue = _issue(row) or (_issue(old) if old else None)
        if issue:
            reasons.add(issue)
            continue
        instant = gacha_instant(row)
        stamp, remainder = divmod(datetime.fromisoformat(instant) - _EPOCH, _MILLISECOND)
        if remainder or not 10**12 <= stamp < 10**13:
            reasons.add("rng_precision_loss")
            continue
        if "timestamp_ms" in row and row["timestamp_ms"] != stamp:
            reasons.add("conflict")
            continue
        pool = _pool(row)
        if old is None:
            additions[pool].append((row, stamp))
            continue
        if (old["item_id"] != row["item_id"] or old["rank"] != row["rank"]
                or old["banner_type"] != pool
                or ("timestamp_ms" in row and old["banner_id"] != row["banner_id"])):
            reasons.add("conflict")
            continue
        if old["timestamp_ms"] != stamp:
            if not is_zzz_time_shift(old, {**row, "time": instant}):
                reasons.add("conflict")
                continue
            shifted += 1
        matched += 1
    return matched, shifted, additions


def _schedules(config, pools, offset):
    """공개 설정에서 서버 현지 전환 시각을 우선하고 UTC 초 경계와 함께 정렬한다."""
    schedules = {pool: {} for pool in pools}
    banners = config["config"]["banners"]
    for key, banner in banners.items():
        pool = str(banner["gacha_type"])
        if pool not in schedules:
            continue
        if (not _digits(key) or len(key) > 16 or int(key) > 2**53 - 1
                or type(banner["gacha_type"]) is not int
                or any(type(banner[k]) is not int for k in ("start", "end"))
                or banner["start"] > banner["end"]):
            raise ValueError("공개 배너 기간을 확인할 수 없습니다.")
        for k in ("rateupS", "rateupA"):
            if not isinstance(banner[k], list) or any(type(i) is not int or i <= 0 for i in banner[k]):
                raise ValueError("공개 픽업 대상을 확인할 수 없습니다.")
        if "assign_from_local" in banner:
            local = datetime.strptime(banner["assign_from_local"], "%Y-%m-%d %H:%M:%S")
            start = local.replace(tzinfo=timezone(timedelta(hours=offset)))
            boundary = (start - _EPOCH) // _MILLISECOND
        elif type(banner.get("assign_from")) is int:
            boundary = banner["assign_from"] * 1000
        else:
            raise ValueError("배너 전환 시각을 확인할 수 없습니다.")
        if boundary in schedules[pool]:
            raise ValueError("같은 유형의 배너 전환 시각이 중복됩니다.")
        schedules[pool][boundary] = key
    return {pool: sorted(starts.items(), reverse=True) for pool, starts in schedules.items()}


def _assigned(schedule, stamp):
    return next((key for boundary, key in schedule if boundary <= stamp), None)


def _signal(row, pool, stamp, schedule, banners):
    key = _assigned(schedule, stamp)
    if key is None or ("timestamp_ms" in row and row["banner_id"] != key):
        raise ValueError("추가할 기록의 회차가 일치하지 않습니다.")
    # 공개 배정 경계는 기간 종료 후에도 마지막 회차를 가리킨다. 신규는 실제 기간도 확인한다.
    banner = banners[key]
    if not banner["start"] <= stamp // 1000 <= banner["end"]:
        raise ValueError("배너 기간을 벗어난 기록이 있습니다.")
    if row.get("source") == "stardb":
        alternative = stamp - 8 * 3_600_000
        if _assigned(schedule, alternative) != key or alternative // 1000 < banner["start"]:
            raise ValueError("두 시각 해석이 모두 같은 회차 기간에 들지 않습니다.")
    return dict(uid=row["record_id"], id=int(row["item_id"]), timestamp=stamp, rarity=int(row["rank"]),
                gacha=int(key), gachaType=int(pool), pity=0, manual=False, no=0, result=0)


def _stats(counts):
    wins = counts["wins"]
    trials = counts["trials"]
    return dict(count2=counts[2], count3=counts[3], count4=counts[4],
                avgPityA=counts["totalA"] / counts[3] if counts[3] else 0,
                avgPityS=counts["totalS"] / counts[4] if counts[4] else 0,
                sChallengeCount=trials, sWinCount=wins, winRate=wins / trials if trials else 0,
                s_challenge_win_streak=counts["max_win"], s_challenge_lose_streak=counts["max_lose"])


def _recalculate(store, pool, banners):
    """유형 내 획득 순서대로 계산한다. 확정 획득은 연속 승패에 포함하지 않는다."""
    rows = store["items"][pool]
    rows.sort(key=_order)
    totals = Counter()
    rounds = defaultdict(Counter)
    pity = {"pityA": 0, "pityS": 0}
    guaranteed = {"A": False, "S": False}
    renumbered = 0
    for no, row in enumerate(rows, 1):
        key = str(row["gacha"])
        stats = rounds[key]
        rank = row["rarity"]
        if row["no"] and row["no"] != no:
            renumbered += 1
        row["no"] = no
        pity["pityA"] += 1
        pity["pityS"] += 1
        totals[rank] += 1
        stats[rank] += 1
        if rank == 2:
            continue
        grade = "S" if rank == 4 else "A"
        row["pity"] = pity["pity" + grade]
        totals["total" + grade] += row["pity"]
        stats["total" + grade] += row["pity"]
        pity["pityA"] = 0
        if rank == 4:
            pity["pityS"] = 0
        targets = banners[key]["rateup" + grade]
        win = row["id"] in targets
        # 복각 첫 S 픽업 보장은 이전 회차에서 넘어온 픽뚫 보장을 소모하지 않는다.
        if rank == 4 and pool in ("12001", "13001") and stats[4] == 1 and win:
            row["result"] = 3
        elif guaranteed[grade]:
            row["result"] = 3
            guaranteed[grade] = False
        elif targets:
            row["result"] = 1 if win else 2
            guaranteed[grade] = not win
            if rank == 4:
                for counts in (totals, stats):
                    counts["trials"] += 1
                    counts["wins"] += int(win)
                    streak = "win" if win else "lose"
                    counts[streak] += 1
                    counts["lose" if win else "win"] = 0
                    counts["max_" + streak] = max(counts["max_" + streak], counts[streak])
    channel = store["gachaTypes"].setdefault(pool, dict(id=int(pool), lastItemId="0"))
    channel.update(_stats(totals), pity=pity)
    for key, counts in rounds.items():
        cache = store["gachaBanners"].setdefault(key, dict(id=int(key), gachaType=int(pool)))
        cache.update(_stats(counts))
    return renumbered


def _complete_store(store, pools):
    # 수집 위치와 원래 설정이 없는 제출용 파일에서 전체 백업을 재구성하지 않는다.
    types = store.get("gachaTypes")
    banners = store.get("gachaBanners")
    if not isinstance(types, dict) or not isinstance(banners, dict):
        return False
    for pool in pools:
        if pool in types:
            channel = types[pool]
            if (not isinstance(channel, dict) or channel.get("id") != int(pool)
                    or not isinstance(channel.get("lastItemId"), str)):
                return False
        for row in store["items"].get(pool, []):
            if (pool not in types or type(row.get("result")) is not int or type(row.get("pity")) is not int):
                return False
    return True


def _merge(data, owner, additions, config):
    merged = deepcopy(data)
    store = rng_store(merged, owner["server"], owner["uid"])
    schedules = _schedules(config, additions, _OFFSETS[owner["server"]])
    banners = config["config"]["banners"]
    renumbered = 0
    for pool, batch in additions.items():
        schedule = schedules[pool]
        rows = store["items"].setdefault(pool, [])
        for row in rows:
            if _assigned(schedule, row["timestamp"]) != str(row["gacha"]):
                raise ValueError("기존 기록의 회차가 현재 공개 일정과 다릅니다.")
        rows.extend(_signal(row, pool, stamp, schedule, banners) for row, stamp in batch)
        for key in {str(row["gacha"]) for row in rows}:
            if key in store["gachaBanners"]:
                cache = store["gachaBanners"][key]
                if not isinstance(cache, dict) or cache.get("id") != int(key) or cache.get("gachaType") != int(pool):
                    raise ValueError("기존 회차 집계가 공개 배너와 다릅니다.")
        renumbered += _recalculate(store, pool, banners)
    return merged, renumbered


def prepare_rngmoe(history: dict, data: dict, *, load_config) -> tuple[dict, dict | None]:
    """보류가 없고 신규 기록이 있을 때만 계정 전체를 보존한 복원 사본을 반환한다."""
    if not isinstance(history, dict) or history.get("game") != "zzz":
        raise ValueError("젠레스 존 제로 계정을 확인하세요.")
    owner = {k: history.get(k) for k in ("game", "server", "uid")}
    parsed = read_history(data, **owner)
    if parsed.get("format") != "rng.moe":
        raise ValueError("젠레스 존 제로의 rng.moe 전체 백업이 필요합니다.")
    records = history.get("records")
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        raise ValueError("호스트 기록 목록을 확인하세요.")
    reasons = set()
    if owner["server"] not in _OFFSETS:
        reasons.add("rng_region")
    try:
        matched, shifted, additions = _compare(records, parsed["records"], reasons)
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError("호스트 기록의 필드를 확인하세요.") from exc
    store = rng_store(data, owner["server"], owner["uid"])
    if not _complete_store(store, additions):
        reasons.add("rng_store")
    for row in parsed["records"]:
        if row["banner_type"] in additions:
            issue = _issue(row)
            if issue:
                reasons.add(issue)
    for pool in additions:
        rows = store["items"].get(pool, [])
        if any(_order(a) >= _order(b) for a, b in zip(rows, rows[1:])):
            reasons.add("conflict")
    merged = None
    renumbered = 0
    if additions and not reasons:
        config = load_config()
        try:
            merged, renumbered = _merge(data, owner, additions, config)
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
            reasons.add("rng_schedule")
    total = len(records)
    ready = total - matched if merged is not None else 0
    summary = {"total": total, "matched": matched, "ready": ready, "held": total - matched - ready,
               "reasons": sorted(reasons)}
    if shifted:
        summary["time_shifted"] = shifted
    if renumbered:
        summary["renumbered"] = renumbered
    return summary, merged
