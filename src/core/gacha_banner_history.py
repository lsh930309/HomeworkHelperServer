"""공개 픽업 일정을 도감에 누적한다. 이력에서는 게임 이름만 읽는다."""

import json
import os
from tempfile import NamedTemporaryFile

from src.core.gacha_catalog import _file_identity, _supported
from src.utils.app_paths import get_gacha_catalog_dir


_POOLS = {"wuwa": ("1",), "zzz": ("2", "3")}


def _windows(game, windows):
    if not isinstance(windows, list):
        raise ValueError
    for row in windows:
        if not isinstance(row, dict) or row.keys() != {"type", "start", "end", "items"}:
            raise ValueError
        start, end, items = row["start"], row["end"], row["items"]
        if (row["type"] not in _POOLS[game] or type(start) is not int or type(end) is not int
                or not 0 < start < end or not isinstance(items, list) or not items
                or not all(_supported(game, item) for item in items) or items != sorted(set(items))):
            raise ValueError
    return windows


def _load(game, path):
    from src.core.gacha_catalog_sources import _unique

    try:
        return _windows(game, json.loads(path.read_bytes(), object_pairs_hook=_unique))
    except FileNotFoundError:
        return []


def read_banner_windows(game: str) -> list[dict]:
    """없는 파일과 손상된 파일 모두 화면에서는 공개 근거가 없는 것으로 처리한다.

    소녀전선2는 설치된 한국판 클라이언트의 발주 표가 과거 회차까지 담고 있어 파일에 누적하지 않고 직접 읽는다.
    """
    if game == "gfl2":
        from src.core.gfl2_table import read_banners

        return read_banners() or []
    if game not in _POOLS:
        return []
    try:
        return _load(game, get_gacha_catalog_dir() / game / "banners.json")
    except (OSError, ValueError, RecursionError):
        return []


def _merge(game, fresh, stopped):
    def key(row):
        return row["type"], row["start"], row["end"], tuple(row["items"])

    path = get_gacha_catalog_dir() / game / "banners.json"
    original = _file_identity(path)
    # 손상된 파일을 빈 목록으로 간주하여 과거 회차를 덮어쓰지 않는다.
    windows = _load(game, path)
    # 동시 복각과 변경된 기간은 각각 보존한다. 충돌 여부는 획득 시점을 대조할 때 판정한다.
    merged = {key(row): row for row in windows}
    if all(key(row) in merged for row in fresh) or stopped():
        return
    merged.update((key(row), row) for row in fresh)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
        tmp.write(json.dumps(list(merged.values()), separators=(",", ":")).encode())
        tmp.close()
        if not stopped() and _file_identity(path) == original:
            os.replace(tmp.name, path)


def sync_banner_history(database_session, stopped, checked: set[str]) -> None:
    """한 점검 주기 안에 새로 이력이 생긴 게임만 추가로 조회한다."""
    from src.core.gacha_catalog_sources import fetch_banner_windows
    from src.data.models import GachaHistory

    pending = _POOLS.keys() - checked
    if not pending or stopped():
        return
    column = GachaHistory.game
    with database_session("gacha_catalog") as db:
        games = [game for game, in db.query(column).filter(column.in_(pending)).distinct()]
    for game in games:
        if stopped():
            return
        checked.add(game)
        try:
            fresh = _windows(game, fetch_banner_windows(game))
            if stopped():
                return
            if not fresh:
                continue
            # 외부 조회 중에 복원된 DB에 이 게임의 기록이 없으면 반영하지 않는다.
            with database_session("gacha_catalog") as db:
                if db.query(column).filter(column == game).first() is not None:
                    _merge(game, fresh, stopped)
        except (OSError, ValueError, RecursionError):
            continue
