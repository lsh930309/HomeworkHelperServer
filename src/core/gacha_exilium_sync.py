"""선택한 호스트 계정과 전용 브라우저에서 읽은 EXILIUM 발주만 대조한다."""

from decimal import Decimal
import json
import time

from src.core import gacha_exilium_backup
from src.core.gacha_exilium import exilium_owners, prepare_exilium
from src.core.gacha_history import _unique_fields, parse_backup_json
from src.data import crud, models


def _snapshot(text: str) -> dict:
    # 키 순서와 3 / 3.0 표기 차이만 무시한다. true와 1, 큰 정수, 배열 순서는 구별한다.
    def number(token):
        value = Decimal(token)
        if not value.is_finite():
            raise ValueError
        return (value,)

    return json.loads(text, object_pairs_hook=_unique_fields, parse_int=number,
                      parse_float=number, parse_constant=number)


def _read(browser) -> str:
    return gacha_exilium_backup.transfer_exilium_backup(browser.read(), seal=False)


def _export(db, browser, owner, uid_masked, original, data):
    history = crud.get_gacha_history(db, **owner)
    db.rollback()  # 사이트에 요청하는 동안 읽기 연결을 점유하지 않는다.
    summary, merged = prepare_exilium(history, data)
    if summary["reasons"] or summary["held"] or not summary["total"]:
        raise crud.GachaHistoryConflict
    if not merged:
        return 0, summary["matched"]

    before = _snapshot(original)
    if before != _snapshot(json.dumps(data, allow_nan=False)):
        # 임의 설정의 소수 자릿수가 손실되면 전체 프로필을 덮어쓸 수 없다.
        raise crud.GachaHistoryConflict
    text = json.dumps(merged, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    expected = _snapshot(text)
    sealed = gacha_exilium_backup.transfer_exilium_backup(text, seal=True)
    if before != _snapshot(_read(browser)):
        raise crud.GachaHistoryConflict
    current = crud.get_dashboard_gacha_uid(db, game="gfl2", server=owner["server"], uid_masked=uid_masked)
    if current != owner["uid"] or history != crud.get_gacha_history(db, **owner):
        raise crud.GachaHistoryConflict
    db.rollback()

    # 복원은 딱 한 번 요청한다. 이후 실패는 반영 여부가 불확실하므로 확인 조회만 반복한다.
    browser.apply(sealed)
    for delay in (0, 0.5, 1.5):
        if delay:
            time.sleep(delay)
        try:
            if expected == _snapshot(_read(browser)):
                return summary["ready"], summary["matched"]
        except (LookupError, OSError, ValueError, ArithmeticError, RecursionError):
            continue
    raise LookupError


def sync_exilium(db, browser, *, direction: str, server=None, uid_masked=None) -> dict:
    def selected_uid():
        if server is not None:
            return crud.get_dashboard_gacha_uid(db, game="gfl2", server=server, uid_masked=uid_masked)
        if direction != "import" or db.query(models.GachaHistory.id).filter_by(game="gfl2").first():
            raise ValueError
        return None

    selected = selected_uid()
    db.rollback()
    original = _read(browser)
    data = parse_backup_json(original)
    if selected is None:
        profiles = exilium_owners(data)
        if len(profiles) != 1:
            raise ValueError
        source, uid = profiles[0]
        _, label = next(crud.dashboard_gacha_labels([("gfl2", source, uid)]))
    else:
        source, uid, label = server, selected, uid_masked

    owner = {"game": "gfl2", "server": source, "uid": uid}
    if direction == "import":
        preview = crud.import_gacha_history(db, **owner, data=data)
        if preview["held"] or preview["reasons"] or not preview["total"] or selected != selected_uid():
            raise crud.GachaHistoryConflict
        saved = crud.import_gacha_history(db, **owner, data=data, expected=preview)
        changed, matched = saved["inserted"], saved["duplicates"]
    elif direction == "export":
        changed, matched = _export(db, browser, owner, label, original, data)
    else:
        raise ValueError
    return {"changed": changed, "matched": matched, "server": source, "uid_masked": label}
