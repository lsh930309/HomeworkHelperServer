"""전용 Firefox에서 선택한 한 사이트와 젠존제 계정의 차이만 한 번 반영한다."""

import json
import time

from src.core.gacha_history import backup_snapshot, parse_backup_json, read_history, stardb_profile
from src.core.gacha_rngmoe import prepare_rngmoe
from src.core.gacha_stardb import prepare_stardb, stardb_submission, verify_stardb_export
from src.data import crud


def _rng_snapshot(text):
    snapshot = backup_snapshot(text)
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("data"), dict):
        raise ValueError
    snapshot["data"].pop("actionIdx", None)
    return snapshot


def _star_profile(data, owner, confirm_server):
    # 내보낸 시각과 다른 게임은 대조 대상에서 제외하되, 서버 근거는 매번 확인한다.
    parsed = read_history(data, **owner)
    profile = stardb_profile(data, parsed)
    if profile is None or not (parsed["server_verified"] or confirm_server):
        raise ValueError
    return {**profile, "list": sorted(profile["list"], key=lambda row: row["id"])}


def _apply(browser, site, owner, data, output, confirm_server):
    text = json.dumps(output, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    expected = _rng_snapshot(text) if site == "rngmoe" else None
    browser.apply(text)
    # 적용은 한 번뿐이다. 직후 사이트에 이전 상태가 남아 있어도 재조회만 한다.
    for delay in (0, 0.5, 1.5):
        if delay:
            time.sleep(delay)
        try:
            after = browser.read()
            if site == "stardb":
                result = verify_stardb_export(
                    owner, output, parse_backup_json(after), before=data, confirm_server=confirm_server,
                )
                if result["status"] == "confirmed":
                    return
            elif _rng_snapshot(after) == expected:
                return
        except (LookupError, OSError, ValueError, ArithmeticError, RecursionError):
            continue
    raise LookupError


def sync_zzz(db, browser, *, site, direction, server, uid_masked, load_config, confirm_server=False) -> dict:
    selection = {"game": "zzz", "server": server, "uid_masked": uid_masked}
    uid = crud.get_dashboard_gacha_uid(db, **selection)
    owner = {"game": "zzz", "server": server, "uid": uid}
    history = crud.get_gacha_history(db, **owner)
    db.rollback()  # 사이트와 통신하는 동안 DB 연결을 점유하지 않는다.
    original = browser.read()
    data = parse_backup_json(original)
    if direction == "import":
        source = {**owner, "site": site, "data": data, "confirm_server": confirm_server}
        summary = crud.import_gacha_history(db, **source)
        db.rollback()
        if summary["reasons"] or summary["held"]:
            raise crud.GachaHistoryConflict
        changed, matched = summary["new"], summary["duplicates"]
    elif direction == "export":
        if site == "stardb":
            summary, candidates = prepare_stardb(history, data, confirm_server=confirm_server, format="rng")
            if "server_unconfirmed" in summary["reasons"]:
                raise crud.GachaHistoryConflict
            # 시각이 다른 기존 ID 등 보류 행은 제출하지 않고, 나머지 누락분만 보낸다.
            output = stardb_submission(candidates) if candidates else None
        elif site == "rngmoe":
            summary, output = prepare_rngmoe(history, data, load_config=load_config)
            if summary["reasons"] or summary["held"]:
                raise crud.GachaHistoryConflict
            if output and backup_snapshot(original) != backup_snapshot(json.dumps(data, allow_nan=False)):
                # 전체 복원 시 설정의 소수 자릿수가 손실되는 경우를 막는다.
                raise crud.GachaHistoryConflict
        else:
            raise ValueError
        changed, matched = summary["ready"], summary["matched"]
    else:
        raise ValueError

    if changed:
        current = browser.read()
        if site == "stardb":
            before = _star_profile(data, owner, confirm_server)
            if before != _star_profile(parse_backup_json(current), owner, confirm_server):
                raise crud.GachaHistoryConflict
        elif _rng_snapshot(original) != _rng_snapshot(current):
            raise crud.GachaHistoryConflict
    try:
        current_uid = crud.get_dashboard_gacha_uid(db, **selection)
    except ValueError:
        raise crud.GachaHistoryConflict from None
    if uid != current_uid or history != crud.get_gacha_history(db, **owner):
        raise crud.GachaHistoryConflict
    if changed and direction == "import":
        saved = crud.import_gacha_history(db, **source, expected=summary)
        changed = saved["inserted"]
        after = crud.import_gacha_history(db, **source)
        if after["duplicates"] != summary["total"]:
            raise LookupError
    elif changed:
        db.rollback()
        _apply(browser, site, owner, data, output, confirm_server)
    return {"changed": changed, "matched": matched, "held": summary["held"],
            "server": server, "uid_masked": uid_masked}
