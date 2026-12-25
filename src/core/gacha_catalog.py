"""공개 도감과 설치 리소스의 그림을 게임·품목별 파일로 등록하고, 대시보드는 로컬 파일만 읽는다."""

import json
import os
import re
from collections.abc import Callable
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from PIL import Image

from src.core import gacha_gfl2_sources
from src.core.gacha_zzz_items import ZZZ_ITEMS
from src.utils.app_paths import get_gacha_catalog_dir
from src.utils.common import get_bundle_resource_path


_MAX_IMAGE_BYTES = 16 * 1024 * 1024
_ART_PROVIDERS = {
    "zzz": {"portrait": {"bundled", "hoyoverse", "enka"}, "ld": {"enka", "nanoka"}, "weapon": {"enka"}},
    "wuwa": {"portrait": {"bundled", "encore", "kuro"}, "ld": {"encore", "kuro"},
             "weapon": {"encore", "kuro", "wuthering-wiki"}},
    "gfl2": {"portrait": {"haoplay", "tsuncloud"}, "ld": {"haoplay"}, "weapon": {"tsuncloud", "gfl2-client"}},
}


def _supported(game, item_id) -> bool:
    return (game in ("wuwa", "zzz", "gfl2") and isinstance(item_id, str)
            and re.fullmatch(r"[1-9][0-9]{0,19}", item_id) is not None)


def _item_path(game: str, item_id: str, *, catalog_dir=None) -> Path:
    if not _supported(game, item_id):
        raise ValueError("게임과 품목 ID를 확인하세요.")
    return (catalog_dir or get_gacha_catalog_dir()) / game / f"{item_id}.zip"


def _metadata(item: dict, hero: bool) -> dict:
    name, kind, rank = item["name"], item["kind"], item["rank"]
    if (not isinstance(name, str) or not name.strip() or len(name) > 128
            or kind not in ("character", "weapon") or rank not in ("1", "2", "3", "4", "5")):
        raise ValueError
    return {"name": name, "kind": kind, "rank": rank, "hero": hero}


def _check_image(raw: bytes, *, client_weapon=False) -> str:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= _MAX_IMAGE_BYTES:
        raise ValueError
    with Image.open(BytesIO(raw), formats=("PNG", "WEBP")) as image:
        if client_weapon and (image.format != "PNG" or image.size != (1024, 512)):
            raise ValueError
        if image.width * image.height > 16_000_000 or image.is_animated:
            raise ValueError
        image.verify()
    with Image.open(BytesIO(raw), formats=("PNG", "WEBP")) as image:
        image.load()
        return Image.MIME[image.format]


def _artwork(game, metadata, artwork):
    purposes = {"icon": "portrait" if metadata["kind"] == "character" else "weapon"}
    if metadata["hero"]:
        if metadata["kind"] != "character":
            raise ValueError
        purposes["hero"] = "ld"
    if not isinstance(artwork, dict) or artwork.keys() != purposes.keys():
        raise ValueError
    for key, purpose in purposes.items():
        info = artwork[key]
        if (not isinstance(info, dict) or info.keys() != {"purpose", "provider"}
                or info["purpose"] != purpose or info["provider"] not in _ART_PROVIDERS[game][purpose]):
            raise ValueError
    return artwork


def _fetch_item(game: str, item_id: str, **options):
    from src.core.gacha_catalog_sources import fetch_catalog_item

    try:
        item = fetch_catalog_item(game, item_id, **options)
        artwork = dict(item["artwork"])
        # 원격 그림은 제공처를 선택할 때 검사한다. 큰 그림만 보완할 때는 로컬 아이콘을 재사용한다.
        icon = item["icon"]
        if icon is None:
            icon, _ = read_catalog_item(game, item_id, "icon")
            artwork["icon"] = options["existing"]["artwork"]["icon"]
        images = {"icon": icon}
        if item.get("hero") is not None:
            if item["hero"] == icon:
                raise ValueError("초상화와 일러스트가 동일한 원본입니다.")
            images["hero"] = item["hero"]
        metadata = _metadata(item, "hero" in images)
        metadata["artwork"] = _artwork(game, metadata, artwork)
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
        if (stopped is not None and stopped()) or _file_identity(path) != original:
            return
        os.replace(tmp.name, path)
    return _metadata(metadata, "hero" in images)


def _before_refresh(path, game, item_id, *, archive_legacy=True):
    original = _file_identity(path)
    if original is None:
        return None, None
    root = path.parents[1]
    current = read_catalog_item(game, item_id, check_files=True, with_artwork=True, catalog_dir=root)
    if (archive_legacy and game == "gfl2" and current is None
            and read_catalog_item(game, item_id, catalog_dir=root) is None):
        # 출처 불명의 구형 자료는 조회에서 이미 제외했다. 새 그림이 없어도 원본은 별도 보관한다.
        backup = root.with_name("gacha_catalog_legacy") / game / path.name
        backup.parent.mkdir(parents=True, exist_ok=True)
        if _file_identity(path) != original:
            raise LookupError
        try:
            os.link(path, backup)
        except FileExistsError:
            if not path.samefile(backup):
                raise LookupError from None
        if _file_identity(path) != original:
            raise LookupError
        path.unlink()
        return None, None
    return original, current


def _pixels(raw):
    with Image.open(BytesIO(raw)) as image:
        return image.width * image.height


def _check_replacement(game, item_id, current, metadata, images, *, catalog_dir=None):
    if not current:
        return
    if any(current[key] != metadata[key] for key in ("kind", "rank")):
        raise LookupError
    for variant in (("icon", "hero") if current["hero"] else ("icon",)):
        # 소전2의 얼굴 전용 그림은 명부 카드보다 작아도 초상화로 우선한다.
        if game == "gfl2" and variant == "icon" and current["kind"] == "character":
            continue
        prior = read_catalog_item(game, item_id, variant, catalog_dir=catalog_dir)
        if prior and (variant not in images or _pixels(images[variant]) < _pixels(prior[0])):
            raise LookupError("기존 고해상도 그림을 유지합니다.")


def register_catalog_item(game: str, item_id: str, *, catalogs=None) -> dict:
    """원본 크기의 아이콘과 선택적 일러스트를 검증한 뒤 품목 전체를 한 번에 교체한다."""
    path = _item_path(game, item_id)
    original, current = _before_refresh(path, game, item_id)
    options = {"catalogs": catalogs} if catalogs is not None else {}
    metadata, images = _fetch_item(game, item_id, **options)
    _check_replacement(game, item_id, current, metadata, images)
    saved = _write_item(path, game, item_id, metadata, images, original=original)
    if not saved:
        raise LookupError("도감이 이미 갱신되었습니다.")
    return saved


def read_catalog_item(game: str, item_id: str, variant: str | None = None, *,
                      check_files=False, with_artwork=False, catalog_dir=None,
                      image_unchanged: Callable[[str], bool] | None = None):
    """미등록·손상은 None, 이미 받은 그림과 같은 버전이면 본문 없이 (None, None)을 반환한다."""
    try:
        path = _item_path(game, item_id, catalog_dir=catalog_dir)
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
            client_weapon = False
            if game == "gfl2" or "artwork" in item:
                artwork = _artwork(game, metadata, item["artwork"])
                client_weapon = artwork["icon"]["provider"] == "gfl2-client"
                if client_weapon and item.get("hero") is not False:
                    return None
                if with_artwork:
                    metadata["artwork"] = artwork
            if check_files and archive.testzip() is not None:
                return None
            if variant is None:
                return metadata
            if variant in ("icon", "hero"):
                if image_unchanged is not None:
                    # 경로를 다시 stat하면 원자적 교체 직전의 그림에 새 파일의 버전이 붙을 수 있다.
                    info = archive.getinfo(variant)
                    file = os.fstat(archive.fp.fileno())
                    version = (f"{game}-{item_id}-{variant}-{file.st_ino:x}-{file.st_mtime_ns:x}"
                               f"-{info.CRC:x}-{info.file_size:x}")
                    if image_unchanged(version):
                        return None, None
                raw = archive.read(variant)
                return raw, _check_image(raw, client_weapon=client_weapon)
    except (BadZipFile, KeyError, OSError, ValueError, TypeError, RuntimeError, SyntaxError,
            Image.DecompressionBombError):
        return None


def _bundled_items(game: str):
    if game == "gfl2":
        return {}
    try:
        path = get_bundle_resource_path(f"src/api/dashboard/frontend/src/assets/gacha/{game}/{game}-labels.json")
        labels = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(labels, dict) and labels and all(
            _supported(game, key) and isinstance(name, str) and name.strip()
            for key, name in labels.items()
        ):
            return labels
    except (OSError, ValueError):
        pass
    # 내장 목록을 판독하지 못한 게임 전체를 미등록으로 간주하지 않는다.
    return None


def _bundled_art(game, item_id, variant):
    # 개발 트리의 원본과 PyInstaller에 들어간 Vite 산출물은 경로·파일명이 다르다.
    stem = f"{game}-{variant}-{item_id}"
    for base in (f"src/api/dashboard/frontend/src/assets/gacha/{game}/{stem}",
                 f"src/api/dashboard/static/dashboard-{stem}"):
        for extension in ("webp", "png", "jpg"):
            path = Path(get_bundle_resource_path(f"{base}.{extension}"))
            if path.is_file():
                return path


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
    pending = {}
    missing_gfl2 = {}
    for key, ranks in needed.items():
        if stopped() or (changed is not None and changed()):
            return
        game, item_id = key
        if key in deferred or bundled[game] is None:
            continue
        try:
            bundled_name = bundled[game][item_id] if item_id in bundled[game] else None
            if bundled_name:
                if game == "zzz":
                    kind, rank = ZZZ_ITEMS.get(item_id, (None, None))
                    if kind != "Agents" or (ranks != {None} and rank not in ranks):
                        continue
                elif not re.fullmatch(r"1[1-6][0-9]{2}", item_id):
                    continue
                if _bundled_art(*key, "hero"):
                    continue
            path = _item_path(*key)
            original, current = _before_refresh(path, *key)
            if current and (current["kind"] != "character" or current["hero"]):
                continue
            # 묶음 판독 중 수동 등록된 그림도 덮어쓰지 않도록 모든 대상의 원래 파일을 먼저 확인한다.
            pending[key] = path, original, current, bundled_name
            if game == "gfl2" and not current:
                missing_gfl2[item_id] = ranks
        except (LookupError, OSError, ValueError):
            deferred.add(key)

    catalogs = {}
    if missing_gfl2 and not stopped():
        gacha_gfl2_sources.prepare_weapon_images(missing_gfl2, catalogs, stopped)

    for key, (path, original, current, bundled_name) in pending.items():
        # 저장 신호는 진행 중인 응답을 버리지 않고 다음 품목부터 새 이력을 읽게 한다.
        if stopped() or (changed is not None and changed()):
            return
        game, item_id = key
        ranks = needed[key]
        try:
            if game == "gfl2" and not current:
                client = gacha_gfl2_sources.client_item(item_id, catalogs)
                if client and ranks != {None} and client[2] not in ranks:
                    deferred.add(key)
                    continue
            # 출처가 없는 예전 아이콘은 새 출처의 그림으로 간주하지 않는다.
            existing = current if current and "artwork" in current else None
            options = {}
            if bundled_name and not existing:
                portrait = _bundled_art(*key, "item")
                # Vite가 같은 초상화를 하나로 합쳤다면 해당 ID의 두 그림을 공개 도감에서 함께 받는다.
                if portrait:
                    options["portrait"] = portrait.read_bytes()
                    _check_image(options["portrait"])
            metadata, images = _fetch_item(*key, catalogs=catalogs, existing=existing, **options)
            if stopped():
                return
            # 등급이 다른 계정이 있어도 일치하는 계정에는 자료를 제공한다.
            if ((ranks != {None} and metadata["rank"] not in ranks)
                    or ((current or bundled_name) and not metadata["hero"])
                    or (bundled_name and (metadata["name"] != bundled_name or metadata["kind"] != "character"
                                          or (game == "zzz" and metadata["rank"] != ZZZ_ITEMS[item_id][1])))):
                deferred.add(key)
                continue
            _check_replacement(game, item_id, current, metadata, images)
            # 복원으로 이력이 교체되거나 그 사이 수동 등록된 자료가 있으면 늦은 응답을 버린다.
            with database_session("gacha_catalog") as db:
                observed = get_gacha_catalog_items(db, game=game, item_id=item_id)
                if {rank for _, _, rank in observed} != ranks or stopped():
                    continue
                saved = _write_item(path, *key, metadata, images, stopped=stopped, original=original)
            if saved and metadata["kind"] == "character" and not metadata["hero"]:
                deferred.add(key)
        except (LookupError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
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
    """대시보드 응답의 최고 등급 행에 픽업 여부(`featured`)를 붙인다.

    명조·젠레스 존 제로는 획득 시점의 공개 일정으로 확인된 픽업만 true로 표시한다.
    소녀전선2는 `attach_catalog`가 붙인 도감 등급을 쓰므로 그 뒤에 호출한다.
    """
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
                _attach_gfl2_featured(account, windows)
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


def _attach_gfl2_featured(account: dict, windows: list[dict]) -> None:
    """한국판 발주 표로 한정 발주(지정 3·군비 강화 4·맞춤·복각 인형 6·무기 7)의 5성을 판정한다.

    상시 발주 5성이면 `featured: false`(반천 실패), 그 밖의 5성이면 `featured: true`다.
    지정·군비 강화는 상시 5성이 픽업인 회차가 있고 같은 유형의 배너가 동시에 여러 개 열리므로,
    획득 시각에 열린 같은 유형 배너의 픽업 5성 합집합에 있으면 상시 5성이어도 true다.
    맞춤·복각은 고를 수 있는 후보가 상시 5성과 겹치지 않아 회차 없이 상시 목록만으로 판정한다.
    저장된 등급이 비어 있으면 화면과 같이 `attach_catalog`가 먼저 붙인 도감 등급으로 5성을 가린다.
    """
    standard = {item for window in windows if window["type"] == "1" for item in window["items"]}
    catalog = account.get("catalog", {})
    for row in account["records"]:
        kind, item_id = row.get("banner_type"), row.get("item_id")
        rank = row.get("rank") or catalog.get(item_id, {}).get("rank")
        if kind not in ("3", "4", "6", "7") or row.get("banner_scheme") != "game" or rank != "5":
            continue
        try:
            instant = datetime.fromisoformat(row.get("time"))
        except (TypeError, ValueError):
            continue
        if instant.tzinfo is None:
            continue
        stamp = instant.timestamp()
        row["featured"] = item_id not in standard or any(
            w["type"] == kind and w["start"] <= stamp < w["end"] + 1 and item_id in w["items"] for w in windows
        )
