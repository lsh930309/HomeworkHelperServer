#!/usr/bin/env python3
"""한국판 설치 리소스의 무기 그림을 도감에 등록한다. 기본 동작은 미리보기다."""

import argparse
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image

from src.core import gacha_catalog as catalog, gfl2_table
from src.utils.app_paths import get_gacha_catalog_dir
from tools.gfl2_weapon_bundle import read_weapon_images


def update_weapons(items, bundle_dir: Path, catalog_dir: Path, *, item_ids=None, apply=False) -> dict[str, str]:
    """설치본 품목표로 대상을 정하고, 그림을 읽기 전 확인한 도감에만 반영한다."""
    if item_ids is None:
        item_ids = [path.stem for path in sorted((catalog_dir / "gfl2").glob("*.zip"))
                    if path.stem in items and items[path.stem][1] == "weapon"]
    results = dict.fromkeys(item_ids, "held")
    counts = Counter(row[3] for row in items.values() if row[1] == "weapon")
    pending = {}
    for item_id in results:
        if item_id not in items:
            continue
        name, kind, rank, key = items[item_id]
        if kind != "weapon" or not gfl2_table.valid_icon_key(key, kind) or counts[key] != 1:
            continue
        try:
            path = catalog._item_path("gfl2", item_id, catalog_dir=catalog_dir)
            metadata = catalog._metadata({"name": name, "kind": kind, "rank": rank}, False)
            metadata["artwork"] = catalog._artwork("gfl2", metadata, {
                "icon": {"provider": "gfl2-client", "purpose": "weapon"},
            })
            # 미리보기와 적용 모두 잘못된 기존 파일은 이동하거나 덮어쓰지 않는다.
            original, current = catalog._before_refresh(path, "gfl2", item_id, archive_legacy=False)
            if original is not None:
                if not current or any(current[k] != metadata[k] for k in ("name", "kind", "rank")):
                    continue
                if current["artwork"] == metadata["artwork"]:
                    if catalog.read_catalog_item("gfl2", item_id, "icon", catalog_dir=catalog_dir):
                        results[item_id] = "existing"
                    continue
            pending[key] = item_id, path, original, current, metadata
        except (OSError, ValueError, LookupError):
            continue

    if not pending:
        return results
    pictures = read_weapon_images(bundle_dir, set(pending))
    for key, (item_id, path, original, current, metadata) in pending.items():
        try:
            raw = pictures[key]
            catalog._check_image(raw, client_weapon=True)
            images = {"icon": raw}
            catalog._check_replacement("gfl2", item_id, current, metadata, images, catalog_dir=catalog_dir)
            if not apply:
                if catalog._file_identity(path) == original:
                    results[item_id] = "ready"
            elif catalog._write_item(path, "gfl2", item_id, metadata, images, original=original):
                results[item_id] = "saved"
        except (OSError, ValueError, LookupError, SyntaxError, Image.DecompressionBombError):
            continue
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, help="한국판 GF2_Exilium_Data 폴더")
    parser.add_argument("--catalog-dir", type=Path, help="도감 루트 폴더(gacha_catalog)")
    parser.add_argument("--item-id", action="append", help="신규 또는 기존 무기 ID. 여러 번 지정 가능")
    parser.add_argument("--apply", action="store_true", help="검증된 그림을 도감에 저장")
    args = parser.parse_args(argv)
    if args.item_id and not all(catalog._supported("gfl2", item_id) for item_id in args.item_id):
        print("무기 품목 ID를 확인하세요.", file=sys.stderr)
        return 2
    try:
        data = args.data_dir or gfl2_table._data_dir()
        if data is None:
            raise ValueError
        items = gfl2_table.read_items(data)
        if not items:
            raise ValueError
        bundles = data / "LocalCache" / "Data" / "AssetBundles_Windows"
        results = update_weapons(items, bundles, args.catalog_dir or get_gacha_catalog_dir(),
                                 item_ids=args.item_id, apply=args.apply)
    except ImportError:
        print("도구용 가상환경에서 python -m pip install UnityPy==1.25.2 lz4==4.4.5 를 실행하세요.",
              file=sys.stderr)
        return 2
    except (OSError, ValueError, LookupError, TypeError):
        print("한국판 품목 표와 설치 리소스 경로를 확인하세요.", file=sys.stderr)
        return 2
    labels = {"ready": "적용 가능", "saved": "저장", "existing": "기존 유지", "held": "보류"}
    for item_id, status in results.items():
        print(item_id, labels[status])
    counts = Counter(results.values())
    print(" · ".join(f"{label} {counts[key]}건" for key, label in labels.items()))
    return int(bool(counts["held"]))


if __name__ == "__main__":
    raise SystemExit(main())
