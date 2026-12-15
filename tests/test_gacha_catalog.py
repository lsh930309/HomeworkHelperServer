"""공개 도감 등록부터 오프라인 대시보드까지 임시 앱 폴더와 합성 자료로 대조한다."""

from importlib import reload
from io import BytesIO
import json

from PIL import Image
import pytest
import requests

from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_history_storage import WUWA, ZZZ, client, pulls, records, save, signals


REGISTER = "/api/gacha-history/catalog"
ART = "/api/dashboard/gacha-art"


@pytest.fixture(autouse=True)
def catalog_dir(resource_test_isolation, tmp_path, monkeypatch):
    monkeypatch.setenv("HH_TEST_APPDATA_DIR", str(tmp_path))
    return tmp_path / "gacha_catalog"


def png(color):
    stream = BytesIO()
    Image.new("RGB", (64, 64), color).save(stream, format="PNG")
    return stream.getvalue()


def register(dashboard, game, item_id):
    response = dashboard.post(REGISTER, json={"game": game, "item_id": item_id})
    assert response.status_code == 200, response.text
    return response.json()


def test_missing_and_invalid_requests_do_not_create_files_or_contact_providers(dashboard, catalog_dir, monkeypatch):
    from src.core import gacha_catalog_sources

    def unexpected(*args):
        pytest.fail("읽기나 잘못된 입력에서 외부 조회가 발생했습니다")

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", unexpected)
    valid = {"game": "wuwa", "item_id": "1404"}
    for data in (None, [], {}, {"game": "wuwa"}, dict(valid, uid="private-value"),
                 dict(valid, game="unknown"), dict(valid, url="https://example.invalid/private-value"),
                 dict(valid, item_id="../private-value"), dict(valid, item_id="１４０４"),
                 dict(valid, item_id="01404"), dict(valid, item_id="1" * 21), dict(valid, item_id=1404)):
        response = dashboard.post(REGISTER, json=data)
        assert 400 <= response.status_code < 500
        assert "private-value" not in response.text
    for path in ("wuwa/1404", "wuwa/1404/icon", "unknown/1404", "wuwa/1404/other"):
        assert dashboard.get(f"{ART}/{path}").status_code == 404
    assert dashboard.get(DASHBOARD).json() == {"accounts": []}
    assert not catalog_dir.exists()


def test_only_matching_games_and_records_receive_local_metadata(dashboard, monkeypatch):
    from src.core import gacha_catalog_sources

    backup = pulls()
    backup["pulls"] = [dict(backup["pulls"][0], resourceId=1404, qualityLevel=5, name="Jiyan", group=1)]
    save(dashboard, WUWA, backup, 1)
    other = signals("31")
    other["list"][0].update(item_id="1404", rank_type="4")
    save(dashboard, ZZZ, other, 1)
    # 다른 계정에 남아 있는 같은 ID의 등급이 다르면 이름·그림을 덧씌우지 않는다.
    owner = {**ZZZ, "uid": "002"}
    mismatched = signals("32", owner=owner)
    mismatched["list"][0].update(item_id="1404", rank_type="3")
    save(dashboard, owner, mismatched, 1)
    original = records(dashboard, WUWA)
    before = dashboard.get(DASHBOARD).json()["accounts"]

    def lookup(game, item_id):
        name = {("wuwa", "1404"): "기염", ("zzz", "1404"): "별개 품목", ("zzz", "1191"): "엘렌"}[game, item_id]
        return dict(name=name, kind="character", rank="5" if game == "wuwa" else "4",
                    icon=png("red" if game == "wuwa" else "green"), hero=None)

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", lookup)
    wuwa = register(dashboard, "wuwa", "1404")
    zzz = register(dashboard, "zzz", "1404")
    register(dashboard, "zzz", "1191")
    assert wuwa["name"] == "기염" and zzz["name"] == "별개 품목"
    assert dashboard.get(f"{ART}/zzz/01404").status_code == 404
    assert dashboard.get(f"{ART}/wuwa/1404/icon").content == png("red")
    assert dashboard.get(f"{ART}/zzz/1404/icon").content == png("green")
    after = dashboard.get(DASHBOARD).json()["accounts"]
    for account in after:
        if account["records"][0]["rank"] == "3":
            assert "catalog" not in account
        else:
            assert account.pop("catalog") == {"1404": wuwa if account["game"] == "wuwa" else zzz}
    assert after == before
    assert records(dashboard, WUWA) == original


def test_repeated_registration_failure_and_offline_reopen(dashboard, catalog_dir, monkeypatch):
    from src.core import gacha_catalog, gacha_catalog_sources

    item = dict(name="보이마스티나", kind="character", rank="5", icon=png("blue"), hero=png("black"))
    meta = dict(name="보이마스티나", kind="character", rank="5", hero=True)
    url = f"{ART}/gfl2/1066"
    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", lambda game, item_id: item.copy())
    for _ in range(2):
        assert register(dashboard, "gfl2", "1066") == meta
    archive, = catalog_dir.rglob("*.zip")
    saved = archive.read_bytes()
    item["icon"] = b"invalid"
    assert dashboard.post(REGISTER, json={"game": "gfl2", "item_id": "1066"}).status_code == 502
    item["icon"] = png("blue")
    assert archive.read_bytes() == saved

    def offline(*args):
        raise requests.ConnectionError("private-value")

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", offline)
    response = dashboard.post(REGISTER, json={"game": "gfl2", "item_id": "1066"})
    assert response.status_code == 502 and "private-value" not in response.text
    assert archive.read_bytes() == saved
    timestamp = archive.stat().st_mtime_ns
    reload(gacha_catalog)
    assert dashboard.get(url).json() == meta
    for variant in ("icon", "hero"):
        image = dashboard.get(f"{url}/{variant}")
        assert image.headers["content-type"] == "image/png"
        assert image.headers["x-content-type-options"] == "nosniff"
        assert image.content == item[variant]
    assert dashboard.get(DASHBOARD).json() == {"accounts": []}
    assert archive.stat().st_mtime_ns == timestamp
    archive.write_bytes(b"broken")
    assert dashboard.get(url).status_code == 404
    assert dashboard.get(f"{url}/icon").status_code == 404
    assert archive.read_bytes() == b"broken"


def gfl_page(objects):
    # 한국어 번역은 표시용 name 번호가 아닌 도감의 종류와 원본 ID로 연결한다.
    data = json.dumps([1, "7:" + json.dumps(objects, separators=(",", ":")) + "\n"])
    return f"<script>self.__next_f.push({data})</script>".encode()


def reply(body=b"", status=200):
    response = requests.Response()
    response.status_code = status
    response._content = body
    response._content_consumed = True
    return response


@pytest.fixture
def catalog_pages(monkeypatch):
    wuwa = "https://api-v2.encore.moe/resource/Data/Game/UI"
    zzz = "https://act-webstatic.hoyoverse.com"
    gfl = "https://cdn.exilium.xyz/dolls"
    pages = {
        "/api/ko/character/1404": {
            "Id": 1404, "Name": {"Content": "기염"}, "QualityId": 5,
            "RoleHeadIconLarge": f"{wuwa}/Head.webp", "FormationRoleCard": f"{wuwa}/Formation.webp",
        },
        "/api/ko/weapon/21020015": {
            "ItemId": 21020015, "WeaponName": "천년의 회류", "QualityId": 5, "Icon": "/Game/UI/T_A.T_A",
        },
        "/ZZZGachaInfo.nap_global.ko-kr.json": {
            "retcode": 0, "data": {"game": "nap", "lang": "ko-kr", "list": [
                {"id": 1191, "name": "엘렌", "rarity": 4,
                 "icon": f"{zzz}/game_record/zzzv2/role_square_avatar/role_square_avatar_1191.png"},
                {"id": 14119, "name": "심해 방문객", "rarity": 4,
                 "icon": f"{zzz}/darkmatter/nap/prod_gf_cn/item_icon_ub3eje/engine.png"},
            ]},
        },
        "/zzz/avatars.json": {"1191": {"Rarity": 4, "Image": "/ui/zzz/IconRole21.png"}},
        "/zzz/weapons.json": {"14119": {"Rarity": 4}},
        "/ko/doll": {
            "messages": {"DOLL_1066": "보이마스티나"},
            "dollsData": [{"id": 1066, "name": "242878", "rarity": 5,
                           "avatar_rate_up": f"{gfl}/Avatar_Head_VoymastinaSSRUP.webp",
                           "avatar_half": f"{gfl}/Avatar_Half_VoymastinaSSR.webp"}],
        },
        "/ko/weapon": {
            "messages": {"WEAPON_10002": "극비 문서"},
            "weaponsData": [{"id": 10002, "name": "28363", "image": "weapons/Weapon_BpSMGssr001_5.webp", "rarity": 5}],
        },
    }
    icons = {
        "Head.webp": "red", "Formation.webp": "blue", "T_A.webp": "green",
        "role_square_avatar_1191.png": "pink", "IconRole21.png": "gold", "engine.png": "cyan",
        "Avatar_Head_VoymastinaSSRUP.webp": "purple", "Avatar_Half_VoymastinaSSR.webp": "yellow",
        "Weapon_BpSMGssr001_5.webp": "brown",
    }

    def get(session, url, **options):
        assert not session.trust_env and not session.cookies and session.auth is None
        assert options["allow_redirects"] is False and options["stream"]
        assert not {"auth", "headers", "cookies", "params", "data", "json"}.intersection(options)
        if url.endswith((".png", ".webp")):
            return reply(png(icons[url.rsplit("/", 1)[-1]]))
        if url.endswith(("/character/21020015", "/weapon/1404")):
            return reply(status=404)
        path, = (key for key in pages if url.endswith(key))
        if path.startswith("/ko/"):
            return reply(gfl_page(pages[path]))
        return reply(json.dumps(pages[path]).encode("utf-8-sig" if path.startswith("/ZZZ") else "utf-8"))

    monkeypatch.setattr(requests.Session, "get", get)
    return pages


@pytest.mark.parametrize("game,item_id,name,color,hero", [
    ("wuwa", "1404", "기염", "red", "blue"),
    ("wuwa", "21020015", "천년의 회류", "green", None),
    ("zzz", "1191", "엘렌", "pink", "gold"),
    ("zzz", "14119", "심해 방문객", "cyan", None),
    ("gfl2", "1066", "보이마스티나", "purple", "yellow"),
    ("gfl2", "10002", "극비 문서", "brown", None),
])
def test_source_to_local_dashboard(dashboard, catalog_pages, game, item_id, name, color, hero):
    expected = {"name": name, "kind": "character" if hero else "weapon",
                "rank": "4" if game == "zzz" else "5", "hero": bool(hero)}
    assert register(dashboard, game, item_id) == expected
    url = f"{ART}/{game}/{item_id}"
    assert dashboard.get(url).json() == expected
    assert dashboard.get(url + "/icon").content == png(color)
    banner_art = dashboard.get(url + "/hero")
    if hero:
        assert banner_art.content == png(hero)
    else:
        assert banner_art.status_code == 404


def test_conflicting_or_unmatched_catalog_entries_are_not_registered(catalog_pages, catalog_dir):
    from src.core.gacha_catalog import register_catalog_item

    catalog_pages["/api/ko/character/1404"]["Id"] = 1405
    catalog_pages["/zzz/avatars.json"]["1191"]["Rarity"] = 3
    catalog_pages["/zzz/avatars.json"]["14119"] = {"Rarity": 4}
    catalog_pages["/ko/doll"]["dollsData"] *= 2
    for game, item_id in (("wuwa", "1404"), ("zzz", "1191"), ("zzz", "14119"),
                          ("gfl2", "1066"), ("gfl2", "28363")):
        with pytest.raises(LookupError):
            register_catalog_item(game, item_id)
    assert not catalog_dir.exists()


def test_public_provider_restricts_addresses_redirects_and_size(monkeypatch):
    from src.core.gacha_catalog_sources import _get

    for url in ("https://example.invalid/image.png", "https://enka.network/other/file.png",
                "https://cdn.exilium.xyz/dolls/../image.png", "https://cdn.exilium.xyz/a.png?uid=1"):
        with pytest.raises(ValueError):
            _get(url, image=True)
    with pytest.raises(ValueError):
        _get("https://api-v2.encore.moe/api/ko/character/1404/private")

    url = "https://exilium.xyz/ko/doll"
    response = reply(status=302)
    monkeypatch.setattr(requests.Session, "get", lambda *args, **kwargs: response)
    with pytest.raises(requests.HTTPError):
        _get(url)
    response = reply()
    response.headers["Content-Length"] = str(8 * 1024 * 1024 + 1)
    with pytest.raises(ValueError):
        _get("https://cdn.exilium.xyz/dolls/test.webp", image=True)
    response = reply(b"x" * (2 * 1024 * 1024 + 1))
    with pytest.raises(ValueError):
        _get(url)


def test_catalog_cli_only_submits_public_fields(monkeypatch, capsys):
    from tools import gacha_history_probe as probe

    def unexpected(*args, **kwargs):
        pytest.fail("도감 등록이 개인 입력 또는 이력 모드에 접근했습니다")

    for name in ("_read_private", "read_backup_file", "_live_wuwa", "_configure_auto"):
        monkeypatch.setattr(probe, name, unexpected)
    calls = []
    item = {"name": "도감 표본", "kind": "character", "rank": "5", "hero": True}

    def post(path, payload):
        calls.append((path, payload))
        return {**item, "extra": "private-value"}

    monkeypatch.setattr(probe, "_post_history", post)
    for game, item_id in (("wuwa", "1404"), ("zzz", "1191"), ("gfl2", "1066")):
        assert probe.main(["--game", game, "--catalog-item", item_id]) == 0
        assert calls == [(REGISTER, {"game": game, "item_id": item_id})]
        calls.clear()
        out, err = capsys.readouterr()
        assert json.loads(out) == item and not err

    for options in (["--file", "private-value"], ["--server", "private-value"], ["--srs-profile", "2"],
                    ["--confirm-server"], ["--preview"], ["--apply"], ["--enable-auto"],
                    ["--disable-auto"], ["--live"]):
        assert probe.main(["--game", "wuwa", "--catalog-item", "1404", *options]) == 2
    assert probe.main(["--game", "gfl2", "--file", "private-value", "--server", "asia"]) == 2
    assert probe.main(["--game", "hsr", "--catalog-item", "1404"]) == 2
    assert probe.main(["--game", "wuwa", "--catalog-item", "../private-value"]) == 2
    assert not calls
    out, err = capsys.readouterr()
    assert not out and "private-value" not in err


def test_catalog_cli_does_not_print_transport_errors(monkeypatch, capsys):
    from tools import gacha_history_probe as probe

    def offline(*args):
        raise requests.ConnectionError("private-value")

    monkeypatch.setattr(probe, "_post_history", offline)
    assert probe.main(["--game", "zzz", "--catalog-item", "1191"]) == 2
    out, err = capsys.readouterr()
    assert not out and err and "private-value" not in err
