"""공개 도감은 게임·품목별 파일로 등록하고, 대시보드는 로컬 파일만 읽는다."""

import json
import os
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from PIL import Image

from src.core import gacha_gfl2_sources
from src.utils.app_paths import get_gacha_catalog_dir
from src.utils.common import get_bundle_resource_path


_MAX_IMAGE_BYTES = 16 * 1024 * 1024


def _supported(game, item_id) -> bool:
    return (game in ("wuwa", "zzz", "gfl2") and isinstance(item_id, str)
            and re.fullmatch(r"[1-9][0-9]{0,19}", item_id) is not None)


def _item_path(game: str, item_id: str) -> Path:
    if not _supported(game, item_id):
        raise ValueError("게임과 품목 ID를 확인하세요.")
    return get_gacha_catalog_dir() / game / f"{item_id}.zip"


def _metadata(item: dict, hero: bool) -> dict:
    name, kind, rank = item["name"], item["kind"], item["rank"]
    if (not isinstance(name, str) or not name.strip() or len(name) > 128
            or kind not in ("character", "weapon") or rank not in ("1", "2", "3", "4", "5")):
        raise ValueError
    return {"name": name, "kind": kind, "rank": rank, "hero": hero}


def _check_image(raw: bytes) -> str:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= _MAX_IMAGE_BYTES:
        raise ValueError
    with Image.open(BytesIO(raw), formats=("PNG", "WEBP")) as image:
        if image.width * image.height > 16_000_000 or image.is_animated:
            raise ValueError
        image.verify()
    with Image.open(BytesIO(raw), formats=("PNG", "WEBP")) as image:
        image.load()
        return Image.MIME[image.format]


def _fetch_item(game: str, item_id: str, **options):
    from src.core.gacha_catalog_sources import fetch_catalog_item

    try:
        item = fetch_catalog_item(game, item_id, **options)
        # 원격 그림은 제공처를 선택할 때 검사한다. 큰 그림만 보완할 때는 로컬 아이콘을 재사용한다.
        icon = item["icon"]
        if icon is None:
            icon, _ = read_catalog_item(game, item_id, "icon")
        images = {"icon": icon}
        if item.get("hero") is not None:
            images["hero"] = item["hero"]
        metadata = _metadata(item, "hero" in images)
    except Exception:
        raise LookupError("공개 도감에서 품목을 확인하지 못했습니다.") from None
    return metadata, images


def _file_identity(path):
    try:
        info = path.stat()
        return info.st_ino, info.st_mtime_ns
    except FileNotFoundError:
        return None


def _write_item(path: Path, game: str, item_id: str, metadata: dict, images: dict, *, stopped=None, original=None):
    # 압축된 그림을 재압축하지 않는다. 같은 폴더에서 교체해 동시 조회에도 완성된 파일만 보인다.
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
        with ZipFile(tmp, "w", compression=ZIP_STORED) as archive:
            archive.writestr("item.json", json.dumps(dict(metadata, game=game, item_id=item_id)))
            for variant, raw in images.items():
                archive.writestr(variant, raw)
        tmp.close()
        if stopped is not None and (stopped() or _file_identity(path) != original):
            return
        os.replace(tmp.name, path)
    return metadata


def register_catalog_item(game: str, item_id: str) -> dict:
    """원본 크기의 아이콘과 선택적 일러스트를 검증한 뒤 품목 전체를 한 번에 교체한다."""
    path = _item_path(game, item_id)
    metadata, images = _fetch_item(game, item_id)
    if not metadata["hero"] and read_catalog_item(game, item_id, "hero", check_files=True):
        raise LookupError("기존 큰 그림을 유지합니다.")
    return _write_item(path, game, item_id, metadata, images)


def read_catalog_item(game: str, item_id: str, variant: str | None = None, *, check_files=False):
    """미등록·손상된 자료는 표시에서 제외한다. 목록 조회에서는 그림을 디코딩하지 않는다."""
    try:
        path = _item_path(game, item_id)
        with ZipFile(path) as archive:
            names = archive.namelist()
            if sorted(names) not in (["icon", "item.json"], ["hero", "icon", "item.json"]):
                return None
            for info in archive.infolist():
                limit = 4096 if info.filename == "item.json" else _MAX_IMAGE_BYTES
                if info.compress_type != ZIP_STORED or not 0 < info.file_size <= limit:
                    return None
            item = json.loads(archive.read("item.json"))
            if item["game"] != game or item["item_id"] != item_id:
                return None
            metadata = _metadata(item, "hero" in names)
            if check_files and archive.testzip() is not None:
                return None
            if variant is None:
                return metadata
            if variant in ("icon", "hero"):
                raw = archive.read(variant)
                return raw, _check_image(raw)
    except (BadZipFile, KeyError, OSError, ValueError, TypeError, RuntimeError, SyntaxError,
            Image.DecompressionBombError):
        return None


def _bundled_items(game: str):
    if game == "gfl2":
        return set()
    try:
        path = get_bundle_resource_path(f"src/api/dashboard/frontend/src/assets/gacha/{game}/{game}-labels.json")
        labels = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(labels, dict) and labels and all(
            _supported(game, key) and isinstance(name, str) and name.strip()
            for key, name in labels.items()
        ):
            return labels.keys()
    except (OSError, ValueError):
        pass
    # 내장 목록을 판독하지 못한 게임 전체를 미등록으로 간주하지 않는다.
    return None


def sync_missing_catalog(database_session, stopped, deferred: set[tuple[str, str]], *, changed=None) -> None:
    """이력 저장과 분리해 고유 품목만 보완한다. 네트워크 대기 중에는 DB를 점유하지 않는다."""
    from src.data.crud import get_gacha_catalog_items

    if stopped():
        return
    with database_session("gacha_catalog") as db:
        rows = get_gacha_catalog_items(db)
    needed = {}
    for game, item_id, rank in rows:
        if _supported(game, item_id):
            needed.setdefault((game, item_id), set()).add(rank)

    bundled = {game: _bundled_items(game) for game in {key[0] for key in needed}}
    catalogs = {}
    for key, ranks in needed.items():
        # 저장 신호는 진행 중인 응답을 버리지 않고 다음 품목부터 새 이력을 읽게 한다.
        if stopped() or (changed is not None and changed()):
            return
        game, item_id = key
        if key in deferred or bundled[game] is None or item_id in bundled[game]:
            continue
        try:
            path = _item_path(*key)
            original = _file_identity(path)
            current = read_catalog_item(*key, check_files=True) if original else None
            if current and (current["kind"] != "character" or current["hero"]):
                continue
            metadata, images = _fetch_item(*key, catalogs=catalogs, existing=current)
            if stopped():
                return
            # 등급이 다른 계정이 있어도 일치하는 계정에는 자료를 제공한다.
            if (ranks != {None} and metadata["rank"] not in ranks) or (current and not metadata["hero"]):
                deferred.add(key)
                continue
            # 복원으로 이력이 교체되거나 그 사이 수동 등록된 자료가 있으면 늦은 응답을 버린다.
            with database_session("gacha_catalog") as db:
                observed = get_gacha_catalog_items(db, game=game, item_id=item_id)
                if {rank for _, _, rank in observed} != ranks or stopped():
                    continue
                saved = _write_item(path, *key, metadata, images, stopped=stopped, original=original)
            if saved and metadata["kind"] == "character" and not metadata["hero"]:
                deferred.add(key)
        except (LookupError, OSError):
            if stopped():
                return
            deferred.add(key)


def attach_catalog(accounts: list[dict]) -> None:
    """현재 응답 안에서만 고유 품목을 한 번씩 읽고 계정별 이력과 일치하는 정보만 연결한다."""
    items = {}
    catalogs = {}
    for account in accounts:
        game = account["game"]
        ranks = {}
        for row in account["records"]:
            if row["item_id"]:
                ranks.setdefault(row["item_id"], set()).add(row["rank"])
        catalog = {}
        for item_id, observed in ranks.items():
            key = game, item_id
            if key not in items:
                item = read_catalog_item(game, item_id)
                if item is None and game == "gfl2" and _supported(game, item_id):
                    # 그림이 준비되지 않아도 한국판 품목 표로 이름과 등급을 표시한다.
                    # 이 정보는 응답에만 넣고 그림 보완은 미등록 품목으로 계속 진행한다.
                    client = gacha_gfl2_sources.client_item(item_id, catalogs)
                    if client is not None:
                        name, kind, rank, _ = client
                        item = {"name": name, "kind": kind, "rank": rank, "hero": False, "icon": False}
                items[key] = item
            item = items[key]
            if item and observed <= {None, item["rank"]}:
                catalog[item_id] = item
        if catalog:
            account["catalog"] = catalog


def attach_featured(accounts: list[dict], schedules: dict[str, list[dict]]) -> None:
    """획득 시점에 공개 픽업임이 확인된 품목만 대시보드 응답에 표시한다."""
    pools = {
        ("wuwa", "game", "1"): "1",
        ("zzz", "game", "2"): "2", ("zzz", "game", "3"): "3",
        ("zzz", "rng.moe", "2001"): "2", ("zzz", "rng.moe", "3001"): "3",
    }
    for account in accounts:
        game, server = account["game"], account.get("server")
        windows = schedules.get(game)
        if not windows:
            continue
        if game == "gfl2":
            if server == "haoplay-kr":
                _attach_gfl2_featured(account["records"], windows)
            continue
        if game == "wuwa" and server in ("asia", "sea", "hmt"):
            rank, margin = "5", 0
        elif game == "zzz" and server in ("asia", "prod_gf_jp"):
            # 공개 일정의 기준 지역이 불명확하므로 모든 지역에 공통인 기간만 쓴다.
            rank, margin = "4", 13 * 3600
        else:
            continue
        for row in account["records"]:
            item_id = row.get("item_id")
            if row.get("rank") != rank or not _supported(game, item_id):
                continue
            pool = pools.get((game, row.get("banner_scheme"), row.get("banner_type")))
            if not pool:
                continue
            # 게임 회차는 일반 유형과의 일관성만 검사한다. 공개 일정의 번호와는 다르다.
            banner = row.get("banner_id")
            if banner is not None and (
                game != "zzz" or not isinstance(banner, str)
                or not re.fullmatch(pool + r"001[0-9]{3}", banner) or banner.endswith("000")
            ):
                continue
            try:
                instant = datetime.fromisoformat(row.get("time"))
            except (TypeError, ValueError):
                continue
            if instant.tzinfo is None:
                continue
            stamp = instant.timestamp()
            # 동시 복각은 획득 ID로 구분하되, 같은 ID의 일정이 서로 충돌하면 보류한다.
            matches = {
                (w["start"], w["end"], tuple(w["items"])) for w in windows
                if w["type"] == pool and item_id in w["items"]
                and w["start"] + margin <= stamp < w["end"] + 1 - margin
            }
            if len(matches) == 1:
                row["featured"] = True


def _attach_gfl2_featured(records: list[dict], windows: list[dict]) -> None:
    """한국판 발주 표로 한정 인형(3)·무기(4) 발주의 5성을 판정한다.

    한 회차에 같은 유형의 배너가 여러 개 열리므로 획득 시각에 열린 같은 유형 배너의 픽업 5성 합집합에 있으면
    `featured: true`, 그 밖에 상시 발주 5성이면 `featured: false`다. 둘 다 아니면 붙이지 않는다.
    선택형(6·7) 등 다른 유형은 개인의 선택을 알 수 없어 판정하지 않는다.
    """
    standard = {item for window in windows if window["type"] == "1" for item in window["items"]}
    for row in records:
        kind = row.get("banner_type")
        if kind not in ("3", "4") or row.get("banner_scheme") != "game" or row.get("rank") not in (None, "5"):
            continue
        try:
            instant = datetime.fromisoformat(row.get("time"))
        except (TypeError, ValueError):
            continue
        if instant.tzinfo is None:
            continue
        stamp = instant.timestamp()
        item_id = row.get("item_id")
        if any(w["type"] == kind and w["start"] <= stamp < w["end"] + 1 and item_id in w["items"] for w in windows):
            row["featured"] = True
        elif item_id in standard:
            row["featured"] = False
