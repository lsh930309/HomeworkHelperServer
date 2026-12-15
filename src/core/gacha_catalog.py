"""공개 도감은 게임·품목별 파일로 등록하고, 대시보드는 로컬 파일만 읽는다."""

import json
import os
import re
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from PIL import Image

from src.utils.app_paths import get_gacha_catalog_dir


_MAX_IMAGE_BYTES = 16 * 1024 * 1024


def _item_path(game: str, item_id: str) -> Path:
    if (game not in ("wuwa", "zzz", "gfl2") or not isinstance(item_id, str)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", item_id)):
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


def register_catalog_item(game: str, item_id: str) -> dict:
    """원본 크기의 아이콘과 선택적 일러스트를 검증한 뒤 품목 전체를 한 번에 교체한다."""
    from src.core.gacha_catalog_sources import fetch_catalog_item

    path = _item_path(game, item_id)
    try:
        item = fetch_catalog_item(game, item_id)
        images = {"icon": item["icon"]}
        if item.get("hero") is not None:
            images["hero"] = item["hero"]
        metadata = _metadata(item, "hero" in images)
        for raw in images.values():
            _check_image(raw)
    except Exception:
        raise LookupError("공개 도감에서 품목을 확인하지 못했습니다.") from None

    # 압축된 그림을 재압축하지 않는다. 같은 폴더에서 교체해 동시 조회에도 완성된 파일만 보인다.
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
        with ZipFile(tmp, "w", compression=ZIP_STORED) as archive:
            archive.writestr("item.json", json.dumps(dict(metadata, game=game, item_id=item_id)))
            for variant, raw in images.items():
                archive.writestr(variant, raw)
        tmp.close()
        os.replace(tmp.name, path)
    return metadata


def read_catalog_item(game: str, item_id: str, variant: str | None = None):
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
            if variant is None:
                return metadata
            if variant in ("icon", "hero"):
                raw = archive.read(variant)
                return raw, _check_image(raw)
    except (BadZipFile, KeyError, OSError, ValueError, TypeError, RuntimeError, SyntaxError,
            Image.DecompressionBombError):
        return None


def attach_catalog(accounts: list[dict]) -> None:
    """현재 응답 안에서만 고유 품목을 한 번씩 읽고 계정별 이력과 일치하는 정보만 연결한다."""
    items = {}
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
                items[key] = read_catalog_item(game, item_id)
            item = items[key]
            if item and observed <= {None, item["rank"]}:
                catalog[item_id] = item
        if catalog:
            account["catalog"] = catalog
