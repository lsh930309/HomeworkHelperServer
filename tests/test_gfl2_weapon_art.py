"""합성 품목표와 그림으로 소전2 무기 한 장의 선별·저장·재조회를 확인한다."""

import json
from zipfile import ZipFile

import pytest

from src.core import gacha_catalog, gacha_catalog_sources
from src.core import gfl2_weapon_bundle as bundle
from test_dashboard_gacha_history import dashboard
from test_gacha_catalog import ART, artwork, catalog_dir, png
from test_gacha_history_storage import client
from test_gfl2_table import game
from tools import gfl2_weapon_art as tool


KEY = "Weapon_Asteria_5"
ITEMS = {"10803": ("참회의 나침반", "weapon", "5", KEY)}
HD = png("royalblue", (1024, 512))
SMALL = png("orange", (256, 256))


def archive(root, item_id="10803", *, game="gfl2", provider="tsuncloud", kind="weapon",
            rank="5", purpose="weapon", icon=SMALL, hero=False):
    path = root / game / f"{item_id}.zip"
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = dict(game=game, item_id=item_id, name=ITEMS["10803"][0], kind=kind, rank=rank,
                hero=hero, artwork=artwork(provider, purpose))
    with ZipFile(path, "w") as out:
        out.writestr("item.json", json.dumps(meta))
        out.writestr("icon", icon)
    return path


def test_cli_preview_then_register_one_new_id_and_serve_original_png(
        game, catalog_dir, dashboard, monkeypatch):
    bundles = game.parent / "AssetBundles_Windows"
    bundles.mkdir()
    args = ["--data-dir", str(game.parents[2]), "--catalog-dir", str(catalog_dir), "--item-id", "10803"]

    def lookup(directory, keys):
        assert directory == bundles and keys == {KEY}
        return {KEY: HD}

    monkeypatch.setattr(tool, "read_weapon_images", lookup)
    assert tool.main(args) == 0
    assert not catalog_dir.exists()
    assert tool.main([*args, "--apply"]) == 0
    path = catalog_dir / "gfl2" / "10803.zip"
    with ZipFile(path) as saved:
        assert sorted(saved.namelist()) == ["icon", "item.json"]
        assert saved.read("icon") == HD
        assert json.loads(saved.read("item.json"))["artwork"] == artwork("gfl2-client", "weapon")
    assert gacha_catalog.read_catalog_item("gfl2", "10803") == {
        "name": "참회의 나침반", "kind": "weapon", "rank": "5", "hero": False,
    }
    url = f"{ART}/gfl2/10803"
    assert dashboard.get(url + "/icon").content == HD
    assert dashboard.get(url + "/hero").status_code == 404


def test_cli_uses_selected_catalog_for_both_comparison_and_save(game, catalog_dir, monkeypatch):
    (game.parent / "AssetBundles_Windows").mkdir()
    default = archive(catalog_dir, rank="4")
    original = default.read_bytes()
    selected = catalog_dir.with_name("copy")
    archive(selected)
    args = ["--data-dir", str(game.parents[2]), "--catalog-dir", str(selected), "--apply"]
    monkeypatch.setattr(tool, "read_weapon_images", lambda *args: {KEY: HD})
    assert tool.main([*args, "--item-id", "../10803"]) == 2
    assert tool.main(args) == 0
    assert gacha_catalog.read_catalog_item("gfl2", "10803", "icon", catalog_dir=selected) == (HD, "image/png")
    assert default.read_bytes() == original


def test_default_upgrades_existing_weapons_only_and_cannot_downgrade(catalog_dir, tmp_path, monkeypatch):
    items = {**ITEMS, "1080": ("인형", "character", "5", "Item_Icon_Gun_AsteriaSSR"),
             "10131": ("신규", "weapon", "3", "Weapon_New_3")}
    target = archive(catalog_dir)
    doll = archive(catalog_dir, "1080", kind="character", purpose="portrait")
    other = archive(catalog_dir, game="wuwa", provider="encore")
    before = {path: path.read_bytes() for path in (target, doll, other)}

    def lookup(directory, keys):
        assert keys == {KEY}
        return {KEY: HD}

    monkeypatch.setattr(tool, "read_weapon_images", lookup)
    assert tool.update_weapons(items, tmp_path, catalog_dir) == {"10803": "ready"}
    assert all(path.read_bytes() == raw for path, raw in before.items())
    assert tool.update_weapons(items, tmp_path, catalog_dir, apply=True) == {"10803": "saved"}
    assert gacha_catalog.read_catalog_item("gfl2", "10803", "icon") == (HD, "image/png")
    assert all(path.read_bytes() == before[path] for path in (doll, other))
    assert not (catalog_dir / "gfl2" / "10131.zip").exists()

    saved = target.stat().st_ino, target.stat().st_mtime_ns, target.read_bytes()
    assert tool.update_weapons(items, tmp_path, catalog_dir, apply=True) == {"10803": "existing"}
    public = dict(name=ITEMS["10803"][0], kind="weapon", rank="5", icon=SMALL,
                  artwork=artwork("tsuncloud", "weapon"))
    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", lambda *args, **kwargs: public)
    with pytest.raises(LookupError):
        gacha_catalog.register_catalog_item("gfl2", "10803")
    assert (target.stat().st_ino, target.stat().st_mtime_ns, target.read_bytes()) == saved


@pytest.mark.parametrize("image", [None, SMALL, png("red", (512, 1024)), HD[:100]],
                         ids=["missing", "small", "vertical", "truncated"])
def test_missing_or_unusable_art_keeps_public_zip(catalog_dir, tmp_path, monkeypatch, image):
    path = archive(catalog_dir)
    original = path.read_bytes()
    monkeypatch.setattr(tool, "read_weapon_images", lambda *args: {KEY: image} if image else {})
    assert tool.update_weapons(ITEMS, tmp_path, catalog_dir, apply=True) == {"10803": "held"}
    assert path.read_bytes() == original


def test_late_result_does_not_replace_concurrent_refresh(catalog_dir, tmp_path, monkeypatch):
    path = archive(catalog_dir)
    refreshed = archive(tmp_path / "refresh", icon=png("green", (256, 256)))
    expected = refreshed.read_bytes()

    def refresh_during_scan(*args):
        refreshed.replace(path)
        return {KEY: HD}

    monkeypatch.setattr(tool, "read_weapon_images", refresh_during_scan)
    assert tool.update_weapons(ITEMS, tmp_path, catalog_dir, apply=True) == {"10803": "held"}
    assert path.read_bytes() == expected


def test_valid_client_weapon_archive_serves_original_hd(catalog_dir):
    archive(catalog_dir, provider="gfl2-client", icon=HD)
    assert gacha_catalog.read_catalog_item("gfl2", "10803", "icon") == (HD, "image/png")


@pytest.mark.parametrize("options", [
    {"game": "zzz"}, {"purpose": "portrait"}, {"kind": "character", "purpose": "portrait"}, {"icon": SMALL},
    {"hero": True},
], ids=["other-game", "other-purpose", "doll", "small", "unexpected-hero"])
def test_client_art_is_for_gfl2_hd_weapons_only(catalog_dir, options):
    archive(catalog_dir, provider="gfl2-client", **{"icon": HD, **options})
    assert gacha_catalog.read_catalog_item(options.get("game", "gfl2"), "10803", "icon") is None


def test_conflicts_and_nonweapon_ids_do_not_trigger_scan_or_overwrite(game, catalog_dir, monkeypatch):
    bundles = game.parent / "AssetBundles_Windows"
    bundles.mkdir()
    path = archive(catalog_dir, rank="4")
    original = path.read_bytes()
    monkeypatch.setattr(tool, "read_weapon_images", lambda *args: pytest.fail("보류 항목을 스캔했습니다"))
    args = ["--data-dir", str(game.parents[2]), "--catalog-dir", str(catalog_dir), "--apply",
            "--item-id", "10803", "--item-id", "1080", "--item-id", "99999"]
    assert tool.main(args) == 1
    assert path.read_bytes() == original
    assert list((catalog_dir / "gfl2").iterdir()) == [path]
    items = {**ITEMS, "10131": ("별도 무기", "weapon", "3", KEY)}
    assert tool.update_weapons(items, bundles, catalog_dir, item_ids=["10131"], apply=True) == {"10131": "held"}


def test_bundle_scan_uses_exact_key_across_renames_and_rejects_duplicates(tmp_path, monkeypatch):
    key = "Weapon_Sample-1_3"
    path = tmp_path / "a.bundle"
    path.write_bytes(b"sample")
    (tmp_path / "short.bundle").write_bytes(b"")
    assert bundle.read_weapon_images(tmp_path, {key}) == {}

    def decode(stream, names):
        assert names == {key + "_1024": key}
        if not stream.read():
            raise EOFError
        yield key, HD

    monkeypatch.setattr(bundle, "_read_bundle", decode)
    path.rename(tmp_path / "renamed.bundle")
    assert bundle.read_weapon_images(tmp_path, {key, "Item_Icon_Gun_1"}) == {key: HD}
    path.write_bytes(b"another candidate")
    assert bundle.read_weapon_images(tmp_path, {key}) == {}


def test_cancelled_scan_does_not_accept_an_unchecked_candidate(tmp_path, monkeypatch):
    from threading import Event

    stopped = Event()
    key = "Weapon_Sample_3"
    for name in ("first", "second"):
        (tmp_path / f"{name}.bundle").write_bytes(b"candidate")

    def decode(stream, names):
        assert not stopped.is_set()
        stopped.set()
        yield key, HD

    monkeypatch.setattr(bundle, "_read_bundle", decode)
    assert bundle.read_weapon_images(tmp_path, {key}, stopped=stopped.is_set) == {}
