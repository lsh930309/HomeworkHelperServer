"""격리된 저장·복원 API와 도감 작업을 연결하고 공개 자료만 합성한다."""

from contextlib import contextmanager
import json
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_catalog import (
    ART, METRIC, METRIC_ART, RETIRED, ROLES, TSUN, artwork, catalog_dir, catalog_pages, png, register,
    replace_responses, reply,
)
from test_gacha_gfl2_collection import OWNER, active, pull, result, submit
from test_gacha_history_import import apply_preview, preview
from test_gacha_history_storage import PATH, WUWA, ZZZ, client, pulls, records, save, signals


@contextmanager
def session(route):
    from src.api import beholder_routes
    from src.data import database

    with beholder_routes.database_coordinator.acquire_request(route), database.SessionLocal() as db:
        yield db


def sync(*, stopped=lambda: False, deferred=None):
    from src.core.gacha_catalog import sync_missing_catalog

    sync_missing_catalog(session, stopped, deferred if deferred is not None else set())


def entries(*items, owner=ZZZ):
    data = signals(*(str(i) for i in range(1, len(items) + 1)), owner=owner)
    for row, item in zip(data["list"], items):
        row.update(item_id=item, rank_type="4")
    return data


def art(name="새 품목", rank="4", provider="enka"):
    return dict(name=name, rank=rank, kind="weapon", icon=png("green"), hero=None,
                artwork=artwork(provider, "weapon"))


def doll(name):
    return dict(name=name, rank="5", kind="character", icon=png("green"), hero=png("yellow"),
                artwork=artwork("tsuncloud", ld="haoplay"))


@pytest.fixture
def wakeup(dashboard):
    dashboard.app.state.gacha_catalog_wakeup = Event()
    return dashboard.app.state.gacha_catalog_wakeup


@pytest.mark.parametrize("overlap", [False, True], ids=["single-save", "save-during-fetch"])
def test_saved_item_is_completed_in_background_without_blocking_history(dashboard, monkeypatch, overlap):
    from src.api import beholder_routes, gacha_history_routes
    from src.core import gacha_catalog_sources

    busy, release, idle, shutdown = Event(), Event(), Event(), Event()

    class Wakeup(Event):
        def wait(self, timeout=None):
            if not self.is_set():
                idle.set()
            return super().wait(timeout)

    wakeup = dashboard.app.state.gacha_catalog_wakeup = Wakeup()
    calls = []

    def fetch(game, item_id, **options):
        calls.append((game, item_id))
        busy.set()
        if not release.wait(5):
            raise TimeoutError
        return art()

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    monkeypatch.setattr(gacha_catalog_sources, "fetch_banner_windows", lambda game: [])
    worker = Thread(target=gacha_history_routes.run_catalog_sync, daemon=True,
                    args=(wakeup, shutdown, beholder_routes.database_coordinator, session))
    worker.start()
    try:
        assert idle.wait(3)
        idle.clear()
        save(dashboard, ZZZ, entries("60001", "60001"), 2)
        assert busy.wait(3)
        expected = [("zzz", "60001")]
        if overlap:
            # 첫 공개 응답이 아직 도착하지 않아도 새 이력이 저장되며 조회 요청은 중복되지 않는다.
            save(dashboard, ZZZ, entries("60001", "60001", "60002"), 1)
            expected.append(("zzz", "60002"))
        original = records(dashboard, ZZZ)
        before = dashboard.get(DASHBOARD).json()["accounts"][0]
        assert len(original) == (3 if overlap else 2) and "catalog" not in before
        release.set()
        assert idle.wait(3)
        after = dashboard.get(DASHBOARD).json()["accounts"][0]
        assert {item_id: item["name"] for item_id, item in after.pop("catalog").items()} == {
            item_id: "새 품목" for _, item_id in expected
        }
        assert after == before and records(dashboard, ZZZ) == original
        assert calls == expected
    finally:
        shutdown.set()
        release.set()
        wakeup.set()
        worker.join(3)
        assert not worker.is_alive()


def test_only_committed_new_history_wakes_catalog(dashboard, wakeup):
    from src.data import database, models

    payload = {**ZZZ, "data": entries("60001")}
    summary = preview(dashboard, payload)
    assert records(dashboard, ZZZ) == [] and not wakeup.is_set()
    apply_preview(dashboard, payload, summary)
    assert wakeup.is_set()
    wakeup.clear()
    apply_preview(dashboard, payload, preview(dashboard, payload))
    save(dashboard, ZZZ, payload["data"], 0)
    assert dashboard.get(DASHBOARD).status_code == 200
    assert dashboard.post(PATH, json={**ZZZ, "data": entries("60002")}).status_code == 409
    assert not wakeup.is_set()
    with database.SessionLocal.begin() as db:
        db.add(models.Process(id="zen", name="합성", user_preset_id="zenless_zone_zero"))
    collected = {**ZZZ, "data": entries("60001", "60002"), "process_id": "zen",
                 "session_id": None, "runtime_token": None}
    assert dashboard.post(PATH + "/collect", json=collected).status_code == 409
    assert dashboard.post(PATH + "/target", json=ZZZ).status_code == 200
    assert not wakeup.is_set()
    assert dashboard.post(PATH + "/collect", json=collected).json() == {"inserted": 1}
    assert wakeup.is_set()
    wakeup.clear()
    with database.gacha_engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER fail BEFORE INSERT ON gacha_history
            BEGIN SELECT RAISE(ABORT, 'synthetic'); END
        """)
    assert dashboard.post(PATH, json={**WUWA, "data": pulls()}).status_code == 500
    assert records(dashboard, WUWA) == [] and not wakeup.is_set()


@pytest.mark.parametrize("game", ["wuwa", "zzz"])
def test_bundled_catalog_matches_source_icons(game):
    directory = Path("src/api/dashboard/frontend/src/assets/gacha") / game
    labels = json.loads((directory / f"{game}-labels.json").read_text(encoding="utf-8"))
    icons = {path.stem.split("-")[-1] for path in directory.glob(f"{game}-item-*")}
    assert icons and icons == labels.keys()


@pytest.mark.parametrize("packaged", [False, True])
def test_only_missing_bundled_character_art_is_completed(
    dashboard, catalog_pages, catalog_dir, monkeypatch, tmp_path, packaged,
):
    from src.core import gacha_catalog

    save(dashboard, ZZZ, entries("1401", "1191", "14119", "54001"), 4)
    original = records(dashboard, ZZZ)
    monkeypatch.setattr(gacha_catalog, "get_bundle_resource_path", lambda name: tmp_path / name)
    src = tmp_path / "src/api/dashboard/frontend/src/assets/gacha/zzz"
    src.mkdir(parents=True)
    labels = {"1401": "앨리스", "1191": "엘렌", "14119": "심해 방문객", "54001": "샤크부"}
    (src / "zzz-labels.json").write_text(json.dumps(labels), encoding="utf-8")
    assets = tmp_path / "src/api/dashboard/static" if packaged else src
    assets.mkdir(parents=True, exist_ok=True)
    prefix = "dashboard-zzz" if packaged else "zzz"
    for item_id in labels:
        (assets / f"{prefix}-item-{item_id}.png").write_bytes(png("green"))
    (assets / f"{prefix}-hero-1191.png").write_bytes(png("blue"))
    hero = "https://enka.network/ui/zzz/IconRole46.png"
    pages = {hero: reply(status=503), "https://static.nanoka.cc/assets/zzz/IconRole46.webp": reply(status=404)}
    calls = replace_responses(monkeypatch, pages)
    deferred = set()
    sync(deferred=deferred)
    assert deferred == {("zzz", "1401")}
    assert not list(catalog_dir.rglob("*.zip"))
    calls.clear()
    sync(deferred=deferred)
    assert not calls
    pages[hero] = reply(png("gold"))
    sync()
    assert [url for url in calls if url.endswith((".webp", ".png"))] == [hero]
    assert dashboard.get(f"{ART}/zzz/1401/icon").content == png("green")
    assert dashboard.get(f"{ART}/zzz/1401/hero").content == png("gold")
    with ZipFile(catalog_dir / "zzz" / "1401.zip") as archive:
        assert json.loads(archive.read("item.json"))["artwork"] == artwork("bundled", ld="enka")
    calls.clear()
    sync()
    assert not calls and records(dashboard, ZZZ) == original


@pytest.mark.parametrize("conflict", ["other-id", "wrong-rank", "wrong-name", "same-image"])
def test_deduplicated_bundle_fetches_only_a_matching_pair_for_missing_item(
    dashboard, catalog_pages, catalog_dir, monkeypatch, tmp_path, conflict,
):
    from src.core import gacha_catalog

    # Vite가 같은 초상화를 한 파일로 합쳐 해당 ID의 파일명으로는 찾을 수 없다.
    save(dashboard, ZZZ, entries("1401"), 1)
    original = records(dashboard, ZZZ)
    monkeypatch.setattr(gacha_catalog, "get_bundle_resource_path", lambda name: tmp_path / name)
    src = tmp_path / "src/api/dashboard/frontend/src/assets/gacha/zzz"
    src.mkdir(parents=True)
    (src / "zzz-labels.json").write_text(json.dumps({"1401": "앨리스", "1191": "엘렌"}), encoding="utf-8")
    assets = tmp_path / "src/api/dashboard/static"
    assets.mkdir(parents=True)
    (assets / "dashboard-zzz-item-1191.png").write_bytes(png("gray"))
    avatars = catalog_pages["/zzz/avatars.json"]
    alice = avatars["1401"]
    names = catalog_pages["/zzz/locs.json"]["ko"]
    hero = "https://enka.network/ui/zzz/IconRole46.png"
    portrait = "https://act-webstatic.hoyoverse.com/game_record/zzzv2/role_square_avatar/role_square_avatar_1401.png"
    pages = {}
    if conflict == "other-id":
        avatars["1402"] = avatars.pop("1401")
    elif conflict == "wrong-rank":
        avatars["1401"] = dict(alice, Rarity=3)
    elif conflict == "wrong-name":
        names["Alice"] = "다른 인물"
    else:
        pages[hero] = reply(png("pink"))
    calls = replace_responses(monkeypatch, pages)
    deferred = set()
    sync(deferred=deferred)
    assert deferred == {("zzz", "1401")}
    assert not list(catalog_dir.rglob("*.zip"))
    assert dashboard.get(f"{ART}/zzz/1401").status_code == 404

    # 이력 재입력 없이 해당 인물의 초상화와 일러스트가 모두 검증되는 시점에 함께 공개한다.
    avatars.pop("1402", None)
    avatars["1401"] = alice
    names["Alice"] = "앨리스"
    pages.clear()
    calls.clear()
    sync()
    assert [url for url in calls if url.endswith((".png", ".webp"))] == [portrait, hero]
    assert dashboard.get(f"{ART}/zzz/1401/icon").content == png("pink")
    assert dashboard.get(f"{ART}/zzz/1401/hero").content == png("gold")
    with ZipFile(catalog_dir / "zzz" / "1401.zip") as archive:
        assert json.loads(archive.read("item.json"))["artwork"] == artwork("hoyoverse", ld="enka")
    assert records(dashboard, ZZZ) == original


@pytest.mark.parametrize("provenance", [None, artwork("exilium", ld="haoplay"), artwork("haoplay", "weapon")])
def test_gfl2_unverified_archives_are_hidden_and_preserved_until_retry(
    dashboard, catalog_pages, catalog_dir, monkeypatch, provenance,
):
    from src.data import database, models

    with database.SessionLocal.begin() as db:
        db.add(models.GachaHistory(game="gfl2", server="asia", uid="001", source_key="1",
                                   position=0, record={"item_id": "1066", "rank": "5"}))
    path = catalog_dir / "gfl2" / "1066.zip"
    backup = catalog_dir.with_name("gacha_catalog_legacy") / "gfl2" / "1066.zip"
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = dict(game="gfl2", item_id="1066", name="보이마스티나", kind="character", rank="5", hero=True)
    if provenance is not None:
        metadata["artwork"] = provenance
    with ZipFile(path, "w") as archive:
        archive.writestr("item.json", json.dumps(metadata))
        archive.writestr("icon", png("gray"))
        archive.writestr("hero", png("red", (512, 512)))
    before = path.read_bytes()
    stamp = path.stat().st_mtime_ns
    url = f"{ART}/gfl2/1066"
    pages = {f"{ROLES}/allroles-roles-1066.png": reply(status=503)}
    calls = replace_responses(monkeypatch, pages)
    for variant in ("", "/icon", "/hero"):
        assert dashboard.get(url + variant).status_code == 404
    assert path.stat().st_mtime_ns == stamp and not backup.exists() and not calls
    deferred = set()
    sync(deferred=deferred)
    assert deferred == {("gfl2", "1066")}
    assert (backup if backup.exists() else path).read_bytes() == before
    assert dashboard.get(url + "/hero").status_code == 404

    pages[f"{TSUN}/avatar/Avatar_Head_VoymastinaSSR.png"] = reply(png("orange", (128, 128)))
    pages[f"{ROLES}/roles-img-Voymastina_pc.png"] = reply(png("gold", (1024, 1158)))
    sync()
    assert backup.read_bytes() == before
    assert dashboard.get(url + "/icon").content == png("orange", (128, 128))
    assert dashboard.get(url + "/hero").content == png("gold", (1024, 1158))
    assert not any(source in url for url in calls for source in RETIRED)
    calls.clear()
    sync()
    assert not calls and backup.read_bytes() == before


def test_deduplicates_across_accounts_not_games_and_preserves_history(dashboard, monkeypatch):
    from src.api import beholder_routes
    from src.core import gacha_catalog_sources

    data = pulls()
    data["pulls"] = [dict(data["pulls"][0], resourceId=60001, group=1)]
    save(dashboard, WUWA, data, 1)
    other = {**ZZZ, "uid": "002"}
    save(dashboard, other, entries("60001", owner=other), 1)
    save(dashboard, ZZZ, entries("60001", "60001", "1191", "007", "60002"), 5)
    original = dashboard.get(DASHBOARD).json()["accounts"]
    calls = []

    def fetch(game, item_id, **options):
        calls.append((game, item_id, beholder_routes.database_coordinator.snapshot().active_requests))
        return art("명조 무기", "3", "encore") if game == "wuwa" else art()

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    register(dashboard, "zzz", "60002")
    calls.clear()
    sync()
    sync()  # 새 프로세스가 빈 재시도 목록으로 시작하는 경우
    assert sorted(calls) == [("wuwa", "60001", 0), ("zzz", "60001", 0)]
    accounts = dashboard.get(DASHBOARD).json()["accounts"]
    assert len(accounts) == 3
    for account in accounts:
        name = "명조 무기" if account["game"] == "wuwa" else "새 품목"
        assert account.pop("catalog")["60001"]["name"] == name
    assert accounts == original


def test_gfl2_rows_and_damaged_images(dashboard, catalog_dir, catalog_pages, monkeypatch):
    from src.core import gacha_catalog_sources
    from src.data import database, models

    # 다른 게임에도 같은 ID가 있는 경우를 포함해 도감 판단에 필요한 저장 열만 넣는다.
    with database.SessionLocal.begin() as db:
        for game, item_id in [("gfl2", "1066"), ("gfl2", "10002"), ("hsr", "1066")]:
            db.add(models.GachaHistory(game=game, server="asia", uid="001", source_key=item_id,
                                       position=0, record={"item_id": item_id, "rank": "5"}))
    get = gacha_catalog_sources._get
    calls = []

    def count(url, **options):
        calls.append(url)
        return get(url, **options)

    monkeypatch.setattr(gacha_catalog_sources, "_get", count)
    sync()
    assert dashboard.get(f"{ART}/gfl2/1066").json()["name"] == "보이마스티나"
    assert dashboard.get(f"{ART}/gfl2/10002").json()["name"] == "극비 문서"
    # 인형 큰 그림을 찾을 때만 공식 명부·상세 페이지를 한 번씩 읽는다.
    assert sorted(url for url in calls if not url.endswith(".png")) == [
        "https://gf2.haoplay.com/kr/roleinfo/", "https://gf2.haoplay.com/kr/roleinfo/allroles.html",
    ]
    path = catalog_dir / "gfl2" / "1066.zip"
    path.write_bytes(path.read_bytes().replace(png("yellow"), b"x" * len(png("yellow"))))
    assert dashboard.get(f"{ART}/gfl2/1066/hero").status_code == 404
    sync()
    assert dashboard.get(f"{ART}/gfl2/1066/hero").content == png("yellow")


@pytest.fixture
def weapon_install(tmp_path, catalog_pages, monkeypatch):
    from src.core import gfl2_table

    data = tmp_path / "GF2_Exilium_Data"
    directory = data / "LocalCache" / "Data" / "AssetBundles_Windows"
    directory.mkdir(parents=True)
    table = catalog_pages["gfl2-client"]
    table["10012"] = ("신규 무기", "weapon", "3", "Weapon_New-1_3")
    table["14119"] = ("획득하지 않은 무기", "weapon", "4", "Weapon_Other_4")
    monkeypatch.setattr(gfl2_table, "_data_dir", lambda: data)
    monkeypatch.setattr(gfl2_table, "read_items", lambda data=None: table)
    return directory, table


def test_gfl2_new_collected_weapons_share_one_scan_and_keep_original_history(
        dashboard, active, wakeup, weapon_install, catalog_dir, monkeypatch):
    from src.api import beholder_routes
    from src.core import gfl2_weapon_bundle

    directory, table = weapon_install
    images = {"10012": png("red", (1024, 512)), "10002": png("blue", (1024, 512))}
    scans = []

    def scan(folder, keys, *, stopped=None):
        assert beholder_routes.database_coordinator.snapshot().active_requests == 0
        scans.append((folder, keys))
        return {table[k][3]: image for k, image in images.items()}

    monkeypatch.setattr(gfl2_weapon_bundle, "read_weapon_images", scan)
    # 한 ID를 두 번 획득하고 다른 ID는 기록에 등급이 없다.
    data = result(pull(), pull(order=1), pull(10002, order=2, rarity=None))
    submit(dashboard, active, data, 3)
    assert wakeup.is_set()
    wakeup.clear()
    original = records(dashboard, OWNER)
    assert dashboard.get(DASHBOARD).status_code == 200 and not scans
    sync()
    assert scans == [(directory, {"Weapon_New-1_3", "Weapon_BpSMGssr001_5"})]
    for item_id, image in images.items():
        path = catalog_dir / "gfl2" / f"{item_id}.zip"
        with ZipFile(path) as archive:
            assert sorted(archive.namelist()) == ["icon", "item.json"]
            assert json.loads(archive.read("item.json"))["artwork"] == artwork("gfl2-client", "weapon")
        assert dashboard.get(f"{ART}/gfl2/{item_id}/icon").content == image
    submit(dashboard, active, data, 0)
    assert not wakeup.is_set()
    sync()
    assert len(scans) == 1 and records(dashboard, OWNER) == original


def test_gfl2_scan_excludes_registered_dolls_other_games_and_ambiguous_keys(
        dashboard, active, weapon_install, monkeypatch):
    from src.core import gacha_catalog, gfl2_weapon_bundle

    _, table = weapon_install
    table["10013"] = ("동일 키", "weapon", "3", table["10012"][3])
    table["10014"] = ("등급 불일치", "weapon", "5", "Weapon_Invalid_5")
    monkeypatch.setattr(gacha_catalog, "_bundled_items", lambda game: {})
    monkeypatch.setattr(gfl2_weapon_bundle, "read_weapon_images", lambda *a, **kw: pytest.fail("불필요한 탐색"))
    register(dashboard, "gfl2", "10002")
    submit(dashboard, active, result(pull(), pull(10002, order=1, rarity=5), pull(1066, order=2),
                                     pull(10014, order=3)), 4)
    save(dashboard, ZZZ, entries("14119"), 1)
    calls = replace_responses(monkeypatch, {})
    sync()
    assert dashboard.get(f"{ART}/gfl2/10002/icon").content == png("brown")
    assert dashboard.get(f"{ART}/gfl2/1066/hero").content == png("yellow")
    assert dashboard.get(f"{ART}/zzz/14119/icon").content == png("cyan")
    for item_id in ("10012", "10014", "14119"):
        assert dashboard.get(f"{ART}/gfl2/{item_id}").status_code == 404
    assert not any(url.startswith(f"{TSUN}/weapon/") for url in calls)


@pytest.mark.parametrize("failure", ["missing", "unavailable", "damaged"])
def test_gfl2_unavailable_local_image_keeps_public_source(
        dashboard, active, weapon_install, monkeypatch, failure):
    from src.core import gfl2_weapon_bundle

    scans = []

    def scan(folder, keys, *, stopped=None):
        scans.append(keys)
        if failure == "unavailable":
            raise OSError
        return {} if failure == "missing" else {"Weapon_BpSMGssr001_5": b"damaged"}

    monkeypatch.setattr(gfl2_weapon_bundle, "read_weapon_images", scan)
    submit(dashboard, active, result(pull(10002, rarity=5)), 1)
    sync()
    assert scans == [{"Weapon_BpSMGssr001_5"}]
    assert dashboard.get(f"{ART}/gfl2/10002/icon").content == png("brown")


@pytest.mark.parametrize("event", ["stop", "history-removed", "registered"])
def test_late_gfl2_scan_cannot_publish_after_change(
        dashboard, active, weapon_install, monkeypatch, event):
    from src.core import gfl2_weapon_bundle
    from src.data import database, models

    stop = Event()
    scanned = Event()

    def scan(folder, keys, *, stopped=None):
        assert keys == {"Weapon_BpSMGssr001_5"}
        scanned.set()
        if event == "stop":
            stop.set()
        elif event == "history-removed":
            with database.SessionLocal.begin() as db:
                db.query(models.GachaHistory).delete()
        else:
            register(dashboard, "gfl2", "10002")
        return {"Weapon_BpSMGssr001_5": png("red", (1024, 512))}

    monkeypatch.setattr(gfl2_weapon_bundle, "read_weapon_images", scan)
    submit(dashboard, active, result(pull(10002, rarity=5)), 1)
    sync(stopped=stop.is_set)
    assert scanned.is_set()
    response = dashboard.get(f"{ART}/gfl2/10002/icon")
    if event == "registered":
        assert response.content == png("brown")
    else:
        assert response.status_code == 404


def test_missing_bundle_never_starts_mass_download(dashboard, monkeypatch, tmp_path):
    from src.core import gacha_catalog, gacha_catalog_sources

    save(dashboard, WUWA, pulls(), 10)
    save(dashboard, ZZZ, entries("60001"), 1)
    path = gacha_catalog.get_bundle_resource_path
    monkeypatch.setattr(gacha_catalog, "get_bundle_resource_path",
                        lambda name: tmp_path / "missing" if "wuwa" in str(name) else path(name))
    calls = []

    def fetch(game, item_id, **options):
        calls.append((game, item_id))
        return art()

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    sync()
    assert calls == [("zzz", "60001")]
    assert dashboard.get(f"{ART}/zzz/60001").status_code == 200


def test_startup_and_timed_retry_do_not_starve_other_items(dashboard, monkeypatch, caplog):
    from src.api import beholder_routes, gacha_history_routes
    from src.core import gacha_catalog_sources

    save(dashboard, ZZZ, entries("60001", "60002"), 2)
    calls = []
    schedules = []
    clock = SimpleNamespace(now=0)
    shutdown = Event()

    def fetch_schedule(game):
        schedules.append((clock.now, game))
        if len(schedules) == 1:
            raise OSError("private-offline")
        return []

    def fetch(game, item_id, **options):
        calls.append((clock.now, item_id))
        if len(calls) == 1:
            raise OSError("private-offline")
        return art()

    class Wakeup(Event):
        def wait(self, timeout=None):
            if clock.now == 0:
                clock.now = 1  # 정기 점검 전에 새 이력 신호가 겹쳐도 실패 항목은 기다린다.
                self.set()
            elif clock.now == 1:
                assert timeout == 29
                clock.now += timeout
            else:
                shutdown.set()
            return self.is_set()

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    monkeypatch.setattr(gacha_catalog_sources, "fetch_banner_windows", fetch_schedule)
    monkeypatch.setattr(gacha_history_routes, "time", SimpleNamespace(monotonic=lambda: clock.now))
    gacha_history_routes.run_catalog_sync(Wakeup(), shutdown, beholder_routes.database_coordinator,
                                          session, retry_seconds=30)
    assert sorted(calls[:2]) == [(0, "60001"), (0, "60002")]
    assert calls[2:] == [(30, calls[0][1])]
    assert schedules == [(0, "zzz"), (30, "zzz")]
    assert "private-offline" not in caplog.text
    assert set(dashboard.get(DASHBOARD).json()["accounts"][0]["catalog"]) == {"60001", "60002"}


def test_restore_discards_pending_result_and_reloads_backup(dashboard, wakeup, monkeypatch):
    from src.api import beholder_routes
    from src.core import gacha_catalog_sources
    from src.data import database, models

    save(dashboard, ZZZ, entries("60001"), 1)
    assert database.prepare_database_startup(beholder_routes.database_coordinator)
    # 복원 전 DB에서는 백업과 다른 품목만 보이도록 한다.
    with database.SessionLocal.begin() as db:
        db.query(models.GachaHistory).delete()
    save(dashboard, ZZZ, entries("60002"), 1)
    wakeup.clear()
    endpoint = "/api/beholder/backups/restore"
    selection = {"slot": 1, "target": "gacha"}
    assert dashboard.post(endpoint + "-preview", json=selection).status_code == 200
    assert dashboard.post(endpoint, json={**selection, "slot": 999}).status_code == 404
    assert not wakeup.is_set()
    calls = []

    def fetch(game, item_id, **options):
        calls.append(item_id)
        if item_id == "60002":
            assert dashboard.post(endpoint, json=selection).json()["ok"]
        return art()

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    sync()
    assert wakeup.is_set() and [r["item_id"] for r in records(dashboard, ZZZ)] == ["60001"]
    assert dashboard.get(f"{ART}/zzz/60002").status_code == 404
    sync()
    assert calls == ["60002", "60001"]
    assert dashboard.get(f"{ART}/zzz/60001").status_code == 200


def test_stopped_or_conflicting_sources_do_not_publish(dashboard, monkeypatch):
    from src.core import gacha_catalog_sources

    data = entries("60001", "60002", "60003")
    del data["list"][2]["rank_type"]
    save(dashboard, ZZZ, data, 3)
    other = {**ZZZ, "uid": "002"}
    mismatch = entries("60001", owner=other)
    mismatch["list"][0]["rank_type"] = "3"
    save(dashboard, other, mismatch, 1)
    stop = Event()
    calls = []

    def fetch(game, item_id, **options):
        calls.append(item_id)
        if len(calls) == 1:
            stop.set()
        return art(rank="3" if item_id == "60002" else "4")

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    sync(stopped=stop.is_set)
    assert len(calls) == 1
    assert dashboard.get(f"{ART}/zzz/{calls[0]}").status_code == 404
    sync()
    accounts = dashboard.get(DASHBOARD).json()["accounts"]
    assert set(accounts[0]["catalog"]) == {"60001", "60003"}
    assert "catalog" not in accounts[1]
    assert dashboard.get(f"{ART}/zzz/60002").status_code == 404


def test_late_hero_does_not_overwrite_refreshed_icon(dashboard, monkeypatch):
    from src.core import gacha_catalog_sources

    save(dashboard, ZZZ, entries("60001"), 1)
    initial = dict(art(), kind="character", artwork=artwork("enka"))
    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", lambda *a, **kw: initial)
    sync()
    url = f"{ART}/zzz/60001"
    assert dashboard.get(url + "/icon").content == initial["icon"]

    def fetch(game, item_id, **options):
        if not options:
            return dict(initial, icon=png("blue"))
        register(dashboard, game, item_id)
        return dict(initial, hero=png("yellow"), artwork=artwork("enka", ld="enka"))

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    sync()
    assert dashboard.get(url + "/icon").content == png("blue")
    assert dashboard.get(url + "/hero").status_code == 404


def test_wuwa_metric_retry_enriches_saved_pull_without_changing_original(dashboard, catalog_pages, monkeypatch):
    from src.core import gacha_catalog

    monkeypatch.setattr(gacha_catalog, "_bundled_items", lambda game: set())
    data = pulls()
    data["pulls"] = [dict(data["pulls"][0], resourceId=1404, qualityLevel=5, group=1)]
    save(dashboard, WUWA, data, 1)
    original = records(dashboard, WUWA)
    # 기본 도감은 응답하지 않고 미러에 남은 기존 링크는 사용하면 안 된다.
    path = f"{METRIC}/character/1404.json"
    row = catalog_pages.pop("/api/ko/character/1404")
    row.update(RoleHeadIconLarge=f"{METRIC_ART}/Head.webp",
               FormationRoleCard="https://wuwatracker.com/api/character-portraits/file/jiyan.png")
    pages = {path: reply(json.dumps(row).encode())}
    calls = replace_responses(monkeypatch, pages)
    deferred = set()
    sync(deferred=deferred)
    url = f"{ART}/wuwa/1404"
    assert dashboard.get(url + "/icon").content == png("red")
    assert dashboard.get(url + "/hero").status_code == 404
    calls.clear()
    sync(deferred=deferred)
    assert not calls
    row.update(FormationRoleCard=f"{METRIC_ART}/Formation.webp")
    pages[path] = reply(json.dumps(row).encode())
    sync()
    assert [p for p in calls if p.endswith(".webp")] == [row["FormationRoleCard"]]
    assert dashboard.get(url + "/hero").content == png("blue")
    assert dashboard.get(url + "/icon").content == png("red")
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert account["catalog"]["1404"] == dict(name="기염", kind="character", rank="5", hero=True)
    assert records(dashboard, WUWA) == original


def test_enka_art_outage_recovers_on_retry_without_new_pulls(dashboard, catalog_pages, monkeypatch):
    from src.core import gacha_catalog

    # 출시 전 묶음에 앨리스가 없었던 호스트를 재현한다.
    monkeypatch.setattr(gacha_catalog, "_bundled_items", lambda game: set())
    save(dashboard, ZZZ, entries("1401", "1401"), 2)
    raw = records(dashboard, ZZZ)
    enka = "https://enka.network/ui/zzz/IconRole46.png"
    nanoka = "https://static.nanoka.cc/assets/zzz/IconRole46.webp"
    failures = {enka: reply(status=503), nanoka: reply(b"broken")}
    calls = replace_responses(monkeypatch, failures)
    deferred = set()
    sync(deferred=deferred)
    url = f"{ART}/zzz/1401"
    assert dashboard.get(url + "/icon").content == png("pink")
    assert dashboard.get(url + "/hero").status_code == 404
    calls.clear()
    sync(deferred=deferred)
    assert not calls
    del failures[nanoka]
    # 기존 아이콘과 다른 인물의 그림을 합치지 않는다.
    names = catalog_pages["/zzz/locs.json"]["ko"]
    names["Alice"] = "다른 인물"
    sync()
    assert dashboard.get(url + "/hero").status_code == 404
    assert not any(path.endswith((".png", ".webp")) for path in calls)
    names["Alice"] = "앨리스"
    sync()
    assert dashboard.get(url + "/hero").content == png("lime")
    assert dashboard.get(url + "/icon").content == png("pink")
    assert [p for p in calls if p.endswith((".png", ".webp"))] == [enka, nanoka]
    calls.clear()
    sync()
    assert not calls
    assert records(dashboard, ZZZ) == raw


def test_delayed_translation_and_hero_can_recover_without_new_pulls(dashboard, catalog_pages, monkeypatch):
    from src.core import gacha_catalog_sources
    from src.data import database, models

    with database.SessionLocal.begin() as db:
        db.add(models.GachaHistory(game="gfl2", server="asia", uid="001", source_key="1",
                                   position=0, record={"item_id": "1066", "rank": "5"}))
    # 클라이언트 표가 없으면 보류하고, 표가 생기면 등록한다. 공식 전신 그림이 나중에 생기면 큰 그림만 보완한다.
    client = catalog_pages.pop("gfl2-client")
    catalog_pages["gfl2-client"] = None
    slides = catalog_pages["/kr/roleinfo/"]
    full = slides.pop("보이마스티나")
    slides["보이마스티나"] = None
    url = f"{ART}/gfl2/1066"
    sync()
    assert dashboard.get(url).status_code == 404
    catalog_pages["gfl2-client"] = dict(client, **{"1066": client["1066"][:3] + (None,)})
    sync()
    assert dashboard.get(url + "/icon").content == png("purple")
    assert dashboard.get(url + "/hero").status_code == 404
    get = gacha_catalog_sources._get
    calls = []

    def count(url, **options):
        if options.get("image"):
            calls.append(url)
        return get(url, **options)

    monkeypatch.setattr(gacha_catalog_sources, "_get", count)
    sync()
    assert not calls
    slides["보이마스티나"] = full
    sync()
    assert dashboard.get(url + "/hero").content == png("yellow")


def test_gfl2_collected_rows_without_rank_attach_catalog_rank_but_keep_source_rank(dashboard, monkeypatch):
    """게임 기록 API에는 등급·이름이 없다. 응답은 원본의 빈 등급을 그대로 두고 도감 등급을 함께 연결해
    화면이 표시·통계 직전에 채우게 한다. 도감에 없는 품목은 연결하지 않는다."""
    from src.core import gacha_catalog_sources, gfl2_table
    from src.data import database, models

    with database.SessionLocal.begin() as db:
        for position, item_id in enumerate(("1066", "1080")):
            record = {"banner_type": "1", "banner_id": None, "record_id": None, "item_id": item_id,
                      "name": None, "rank": None, "count": None, "time": f"2026-12-0{position + 1}T00:00:00+00:00",
                      "offset_minutes": 0, "group": 1, "is_sorted": True}
            db.add(models.GachaHistory(game="gfl2", server="asia", uid="001", source_key=str(position + 1),
                                       position=position, record=record))

    def fetch(game, item_id, **options):
        if item_id == "1080":
            raise LookupError  # 공개 도감에 아직 없는 품목
        return doll("보이마스티나")

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    deferred = set()
    sync(deferred=deferred)
    assert deferred == {("gfl2", "1080")}

    response = dashboard.get(DASHBOARD)
    assert response.status_code == 200, response.text
    account, = (a for a in response.json()["accounts"] if a["game"] == "gfl2")
    assert account["catalog"] == {"1066": {"name": "보이마스티나", "kind": "character", "rank": "5", "hero": True}}
    assert {(r["item_id"], r["rank"], r["name"]) for r in account["records"]} == {
        ("1066", None, None), ("1080", None, None)}

    # 표가 생기고 그림은 여전히 없을 때, 조회가 자료를 등록하거나 DB 원본을 보완해서는 안 된다.
    table = {"1066": ("다른 표기", "character", "5", None), "1080": ("새 인형", "character", "5", None)}
    monkeypatch.setattr(gfl2_table, "read_items", lambda: table)
    before = records(dashboard, dict(game="gfl2", server="asia", uid="001"))
    sync()
    waiting, = dashboard.get(DASHBOARD).json()["accounts"]
    assert waiting["records"] == account["records"]
    assert waiting["catalog"]["1066"] == account["catalog"]["1066"]
    assert waiting["catalog"]["1080"] == dict(name="새 인형", kind="character", rank="5", hero=False, icon=False)
    assert dashboard.get(f"{ART}/gfl2/1080/icon").status_code == 404

    # 별도 이력 추가 없이 그림이 복구되면 기존 ZIP 등록과 재조회 경로를 탄다.
    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item",
                        lambda *args, **opts: doll("새 인형"))
    sync()
    table.clear()
    ready, = dashboard.get(DASHBOARD).json()["accounts"]
    assert ready["catalog"]["1080"] == dict(name="새 인형", kind="character", rank="5", hero=True)
    assert dashboard.get(f"{ART}/gfl2/1080/icon").content == png("green")
    assert records(dashboard, dict(game="gfl2", server="asia", uid="001")) == before
