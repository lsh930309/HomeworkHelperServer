"""공개 도감 등록부터 오프라인 대시보드까지 임시 앱 폴더와 합성 자료로 대조한다."""

from importlib import reload
from io import BytesIO
import json
from zipfile import ZipFile

from PIL import Image
import pytest
import requests

from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_history_storage import WUWA, ZZZ, client, pulls, records, save, signals


REGISTER = "/api/gacha-history/catalog"
ART = "/api/dashboard/gacha-art"
METRIC = "https://raw.githubusercontent.com/WuwaMetric/WuwaMetric-Data/main/ko-kr"
METRIC_ART = "https://api.encore.moe/resource/Data/Game/UI"
KURO = "https://guide-server.aki-game.net"
ROSTER = "https://gf2.haoplay.com/kr/roleinfo/allroles.html"
DETAIL = "https://gf2.haoplay.com/kr/roleinfo/"
ROLES = "https://res.17996cdn.net/gf2/kr/images/home/roles"
TSUN = "https://planner.gfl.tsuncloud.com/v1/gfl2-global/icons"
# 도감에서 제외한 소녀전선2 출처. 어떤 요청도 이 주소로 가지 않아야 한다.
RETIRED = ("gf2kr", "exilium.xyz", "gfl2-team-builder", "wiki.gfl.tsuncloud.com")


def roster(cards):
    """공식 명부 카드 {게임 ID: 한국어 이름}."""
    return "".join(
        f'<a class="allroles-roles-main-div" href="./?role={n}" target="_blank">'
        f'<div class="allroles-roles-image-div"><img src="{ROLES}/allroles-roles-{item_id}.png" /></div>'
        f'<div class="allroles-roles-name-name-div">\n  {name}\n  <div class="icon"><img src="x" /></div></div></a>'
        for n, (item_id, name) in enumerate(cards.items()))


def detail(slides):
    """공식 상세 슬라이드 {한국어 이름: 전신 그림 파일 또는 None}."""
    return "".join(
        f'<div class="swiper-slide swiper-slide{n}"><div class="role-name">{name}</div>'
        f'<div class="des-right">'
        + (f'<img class="ppcc" src="{ROLES}/{file}?v=1" /><img src="{ROLES}/{file.replace("_pc", "_m")}" />'
           if file else "")
        + "</div></div>"
        for n, (name, file) in enumerate(slides.items()))


@pytest.fixture(autouse=True)
def catalog_dir(resource_test_isolation, tmp_path, monkeypatch):
    monkeypatch.setenv("HH_TEST_APPDATA_DIR", str(tmp_path))
    return tmp_path / "gacha_catalog"


def png(color, size=(64, 64)):
    stream = BytesIO()
    Image.new("RGB", size, color).save(stream, format="PNG")
    return stream.getvalue()


def artwork(provider, purpose="portrait", ld=None):
    result = {"icon": {"provider": provider, "purpose": purpose}}
    if ld:
        result["hero"] = {"provider": ld, "purpose": "ld"}
    return result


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
                    artwork=artwork("encore" if game == "wuwa" else "enka"),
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


def test_catalog_image_revalidates_without_reading_or_decoding_the_image(
    dashboard, catalog_pages, monkeypatch,
):
    register(dashboard, "zzz", "1401")
    url = f"{ART}/zzz/1401"
    first = dashboard.get(f"{url}/hero")
    assert first.status_code == 200 and first.content == png("gold")
    tag = first.headers["etag"]
    assert first.headers["cache-control"] == "private, no-cache"
    assert first.headers["x-content-type-options"] == "nosniff"
    for path in (url, DASHBOARD):
        metadata = dashboard.get(path, headers={"If-None-Match": tag})
        assert metadata.status_code == 200 and metadata.headers["cache-control"] == "no-store"
        assert "etag" not in metadata.headers

    read = ZipFile.read

    def metadata_only(archive, name, *args, **kwargs):
        assert name == "item.json"
        return read(archive, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "read", metadata_only)
    monkeypatch.setattr(Image, "open", lambda *a, **kw: pytest.fail("이미 받은 그림을 다시 디코딩했습니다"))
    for match in (tag, '"other", ' + tag.removeprefix("W/")):
        cached = dashboard.get(f"{url}/hero", headers={"If-None-Match": match})
        assert cached.status_code == 304 and cached.content == b""
        for name in ("etag", "cache-control", "x-content-type-options"):
            assert cached.headers[name] == first.headers[name]


def test_image_revalidation_distinguishes_variants_items_and_replacements(
    dashboard, catalog_pages, monkeypatch,
):
    for game, item_id in (("zzz", "1401"), ("zzz", "1191"), ("wuwa", "1404")):
        register(dashboard, game, item_id)
    url = f"{ART}/zzz/1401/hero"
    tag = dashboard.get(url).headers["etag"]
    headers = {"If-None-Match": tag}
    for path, color in (("zzz/1401/icon", "pink"), ("zzz/1191/hero", "gold"), ("wuwa/1404/hero", "blue")):
        other = dashboard.get(f"{ART}/{path}", headers=headers)
        assert other.status_code == 200 and other.content == png(color)
        assert other.headers["etag"] != tag

    updated = png("purple", (128, 128))
    replace_responses(monkeypatch, {"https://enka.network/ui/zzz/IconRole46.png": reply(updated)})
    register(dashboard, "zzz", "1401")
    fresh = dashboard.get(url, headers=headers)
    assert fresh.status_code == 200 and fresh.content == updated
    assert fresh.headers["etag"] != tag


def test_image_revalidation_fails_closed_on_invalid_or_deleted_art(dashboard, catalog_dir, catalog_pages):
    register(dashboard, "gfl2", "1066")
    url = f"{ART}/gfl2/1066/hero"
    tag = dashboard.get(url).headers["etag"]
    path = catalog_dir / "gfl2" / "1066.zip"
    with ZipFile(path) as archive:
        item = json.loads(archive.read("item.json"))
        icon, hero = archive.read("icon"), archive.read("hero")

    def unavailable():
        for match in (tag, "*"):
            response = dashboard.get(url, headers={"If-None-Match": match})
            assert response.status_code == 404 and response.headers["cache-control"] == "no-store"
            assert "etag" not in response.headers

    for metadata, image in ((item, b"broken"), (dict(item, artwork={}), hero)):
        with ZipFile(path, "w") as archive:
            archive.writestr("item.json", json.dumps(metadata))
            archive.writestr("icon", icon)
            archive.writestr("hero", image)
        before = path.read_bytes()
        unavailable()
        assert path.read_bytes() == before
    path.unlink()
    unavailable()
    assert not path.exists()


def test_repeated_registration_failure_and_offline_reopen(dashboard, catalog_dir, catalog_pages, monkeypatch):
    from src.core import gacha_catalog

    half = f"{TSUN}/portrait/Avatar_Half_VoymastinaSSR.png"
    item = dict(icon=png("purple"), hero=png("yellow"))
    meta = dict(name="보이마스티나", kind="character", rank="5", hero=True)
    url = f"{ART}/gfl2/1066"
    for _ in range(2):
        assert register(dashboard, "gfl2", "1066") == meta
    archive, = catalog_dir.rglob("*.zip")
    saved = archive.read_bytes()
    for broken in (f"{ROLES}/allroles-roles-1066.png", f"{ROLES}/roles-img-Voymastina_pc.png"):
        with monkeypatch.context() as patch:
            calls = replace_responses(patch, {broken: reply(b"broken"), half: reply(b"broken")})
            assert dashboard.post(REGISTER, json={"game": "gfl2", "item_id": "1066"}).status_code == 502
            assert broken in calls and half not in calls
            assert archive.read_bytes() == saved

    def offline(*args, **kwargs):
        raise requests.ConnectionError("private-value")

    monkeypatch.setattr(requests.Session, "get", offline)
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


def test_register_does_not_replace_better_art_with_a_smaller_image(
    dashboard, catalog_dir, catalog_pages, monkeypatch,
):
    full = f"{ROLES}/roles-img-Voymastina_pc.png"
    original = png("blue", (1130, 1158))
    pages = {full: reply(original)}
    replace_responses(monkeypatch, pages)
    assert register(dashboard, "gfl2", "1066")["hero"]
    path = catalog_dir / "gfl2" / "1066.zip"
    saved = path.read_bytes()
    pages[full] = reply(png("gray", (512, 512)))
    assert dashboard.post(REGISTER, json={"game": "gfl2", "item_id": "1066"}).status_code == 502
    assert path.read_bytes() == saved
    assert dashboard.get(f"{ART}/gfl2/1066/hero").content == original


def test_register_discards_a_late_response_after_another_registration(dashboard, monkeypatch):
    from src.core import gacha_catalog, gacha_catalog_sources

    first = dict(name="앨리스", kind="character", rank="4", icon=png("blue"), hero=png("red"),
                 artwork=artwork("hoyoverse", ld="enka"))
    latest = dict(first, icon=png("green"), hero=png("gold"))

    def fetch(game, item_id, **options):
        monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", lambda *a, **kw: latest)
        gacha_catalog.register_catalog_item(game, item_id)
        return first

    monkeypatch.setattr(gacha_catalog_sources, "fetch_catalog_item", fetch)
    assert dashboard.post(REGISTER, json={"game": "zzz", "item_id": "1401"}).status_code == 502
    for variant in ("icon", "hero"):
        assert dashboard.get(f"{ART}/zzz/1401/{variant}").content == latest[variant]


def test_same_bytes_cannot_replace_a_valid_portrait_and_illustration_pair(
    dashboard, catalog_dir, catalog_pages, monkeypatch,
):
    assert register(dashboard, "zzz", "1401")["hero"]
    archive = catalog_dir / "zzz" / "1401.zip"
    saved = archive.read_bytes()
    replace_responses(monkeypatch, {"https://enka.network/ui/zzz/IconRole46.png": reply(png("pink"))})
    assert dashboard.post(REGISTER, json=dict(game="zzz", item_id="1401")).status_code == 502
    assert archive.read_bytes() == saved
    assert dashboard.get(f"{ART}/zzz/1401/hero").content == png("gold")


def reply(body=b"", status=200):
    response = requests.Response()
    response.status_code = status
    response._content = body
    response._content_consumed = True
    return response


def check_public_request(session, url, options):
    if "wuwatracker.com" in url:
        pytest.fail("도감 요청이 WuWa Tracker로 전달되었습니다")
    assert not session.trust_env and not session.cookies and session.auth is None
    assert options["allow_redirects"] is False and options["stream"]
    assert not {"auth", "cookies", "params", "data", "json"}.intersection(options)
    if url.startswith(f"{KURO}/introduction/info?"):
        assert options["headers"] == {"x-language": "ko"}
    else:
        assert "headers" not in options


def replace_responses(monkeypatch, responses):
    """도감의 지정한 공개 요청만 대체하고 시도한 주소를 기록한다."""
    get = requests.Session.get
    calls = []

    def intercept(session, url, **kwargs):
        calls.append(url)
        if url not in responses:
            return get(session, url, **kwargs)
        check_public_request(session, url, kwargs)
        response = responses[url]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(requests.Session, "get", intercept)
    return calls


@pytest.fixture
def catalog_pages(monkeypatch):
    wuwa = "https://api-v2.encore.moe/resource/Data/Game/UI"
    pages = {
        "/api/ko/character/1404": {
            "Id": 1404, "Name": {"Content": "기염"}, "QualityId": 5,
            "RoleHeadIconLarge": f"{wuwa}/Head.webp", "FormationRoleCard": f"{wuwa}/Formation.webp",
        },
        "/api/ko/weapon/21020015": {
            "ItemId": 21020015, "WeaponName": "천년의 회류", "QualityId": 5, "Icon": "/Game/UI/T_A.T_A",
        },
        "/zzz/locs.json": {
            "ko": {"Ellen": "엘렌", "Alice": "앨리스", "Weapon_Name": "심해 방문객"},
            "en": {"Ellen": "Ellen", "Alice": "Alice", "Weapon_Name": "Deep Sea Visitor"},
        },
        "/zzz/avatars.json": {
            "1191": {"Rarity": 4, "Name": "Ellen", "Image": "/ui/zzz/IconRole21.png",
                     "CircleIcon": "/ui/zzz/IconRoleCircle21.png"},
            "1401": {"Rarity": 4, "Name": "Alice", "Image": "/ui/zzz/IconRole46.png",
                     "CircleIcon": "/ui/zzz/IconRoleCircle46.png"},
        },
        "/zzz/weapons.json": {
            "14119": {"Rarity": 4, "ItemName": "Weapon_Name", "ImagePath": "/ui/zzz/Weapon_S_1191.png"},
        },
        "/kr/roleinfo/allroles.html": {"1066": "보이마스티나"},
        "/kr/roleinfo/": {"보이마스티나": "roles-img-Voymastina_pc.png"},
        # 설치된 소녀전선2 클라이언트 표(품목 ID: 이름, 종류, 등급, 아이콘 키)
        "gfl2-client": {
            "1066": ("보이마스티나", "character", "5", "Item_Icon_Gun_VoymastinaSSR"),
            "10002": ("극비 문서", "weapon", "5", "Weapon_BpSMGssr001_5"),
        },
    }
    icons = {
        "Head.webp": "red", "Formation.webp": "blue", "T_A.webp": "green",
        "role_square_avatar_1191.png": "pink", "IconRole21.png": "gold", "Weapon_S_1191.png": "cyan",
        "role_square_avatar_1401.png": "pink", "IconRoleCircle46.png": "orange",
        "IconRole46.png": "gold", "IconRole46.webp": "lime",
        "allroles-roles-1066.png": "purple", "roles-img-Voymastina_pc.png": "yellow",
        "Avatar_Half_VoymastinaSSR.png": "white", "Weapon_BpSMGssr001_5_256.png": "brown",
    }

    def get(session, url, **options):
        check_public_request(session, url, options)
        if url.endswith((".png", ".webp")):
            color = icons.get(url.rsplit("/", 1)[-1])
            return reply(png(color)) if color else reply(status=404)
        path = next((key for key in pages if url.endswith(key)), None)
        if not path:
            return reply(status=404)
        if path.startswith("/kr/"):
            return reply((roster if path.endswith(".html") else detail)(pages[path]).encode())
        return reply(json.dumps(pages[path]).encode())

    from src.core import gfl2_table

    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(gfl2_table, "read_items", lambda: pages["gfl2-client"])
    return pages


@pytest.mark.parametrize("game,item_id,name,color,hero", [
    ("wuwa", "1404", "기염", "red", "blue"),
    ("wuwa", "21020015", "천년의 회류", "green", None),
    ("zzz", "1191", "엘렌", "pink", "gold"),
    ("zzz", "14119", "심해 방문객", "cyan", None),
    ("gfl2", "1066", "보이마스티나", "purple", "yellow"),
    ("gfl2", "10002", "극비 문서", "brown", None),
])
def test_source_to_local_dashboard(dashboard, catalog_pages, catalog_dir, game, item_id, name, color, hero):
    expected = {"name": name, "kind": "character" if hero else "weapon",
                "rank": "4" if game == "zzz" else "5", "hero": bool(hero)}
    assert register(dashboard, game, item_id) == expected
    sources = {
        "wuwa": artwork("encore", ld="encore") if hero else artwork("encore", "weapon"),
        "zzz": artwork("hoyoverse", ld="enka") if hero else artwork("enka", "weapon"),
        "gfl2": artwork("haoplay", ld="haoplay") if hero else artwork("tsuncloud", "weapon"),
    }
    with ZipFile(catalog_dir / game / f"{item_id}.zip") as archive:
        assert sorted(archive.namelist()) == sorted(["item.json", *sources[game]])
        assert json.loads(archive.read("item.json")) == dict(
            expected, game=game, item_id=item_id, artwork=sources[game])
    url = f"{ART}/{game}/{item_id}"
    assert dashboard.get(url).json() == expected
    assert dashboard.get(url + "/icon").content == png(color)
    banner_art = dashboard.get(url + "/hero")
    if hero:
        assert banner_art.content == png(hero)
    else:
        assert banner_art.status_code == 404


def test_alice_recovers_only_missing_images_by_asset_key(dashboard, catalog_pages, monkeypatch):
    # 앨리스는 게임 ID 1401과 원화 번호 46이 다르다. 공식 초상화만 게임 ID를 쓴다.
    official = "https://act-webstatic.hoyoverse.com/game_record/zzzv2/role_square_avatar/role_square_avatar_1401.png"
    circle = "https://enka.network/ui/zzz/IconRoleCircle46.png"
    enka = "https://enka.network/ui/zzz/IconRole46.png"
    nanoka = "https://static.nanoka.cc/assets/zzz/IconRole46.webp"
    failures = {}
    calls = replace_responses(monkeypatch, failures)
    url = f"{ART}/zzz/1401"
    for failed, paths, colors in [
        ({}, [official, enka], ("pink", "gold")),
        ({official: reply(status=302)}, [official, circle, enka], ("orange", "gold")),
        ({enka: reply(b"broken")}, [official, enka, nanoka], ("pink", "lime")),
    ]:
        failures.clear()
        failures.update(failed)
        calls.clear()
        assert register(dashboard, "zzz", "1401") == dict(name="앨리스", kind="character", rank="4", hero=True)
        assert dashboard.get(url + "/icon").content == png(colors[0])
        assert dashboard.get(url + "/hero").content == png(colors[1])
        assert [p for p in calls if p.endswith((".png", ".webp"))] == paths
        assert all("starward" not in p for p in calls)


def test_missing_korean_name_and_skin_do_not_register_guesses(dashboard, catalog_pages, monkeypatch):
    calls = replace_responses(monkeypatch, {})
    del catalog_pages["/zzz/locs.json"]["ko"]["Alice"]
    payload = dict(game="zzz", item_id="1401")
    assert dashboard.post(REGISTER, json=payload).status_code == 502
    assert not any(p.endswith((".png", ".webp")) for p in calls)
    catalog_pages["/zzz/locs.json"]["ko"]["Alice"] = "앨리스"
    catalog_pages["/zzz/avatars.json"]["1401"]["Image"] = "/ui/zzz/IconRole46_01.png"
    assert not register(dashboard, "zzz", "1401")["hero"]
    assert not any("IconRole46" in p for p in calls)


def test_wuwa_kuro_then_metric_fill_only_missing_art(dashboard, catalog_pages, monkeypatch):
    kuro = f"{KURO}/role/avatar/list"
    material = "https://guide-res.aki-game.net/introduction/material/a/"
    card = f"{METRIC_ART}/Hiyuki.webp"
    hero = f"{METRIC_ART}/FormationHiyuki.webp"
    metric = dict(Id=1108, Name={"Content": "히유키"}, QualityId=5, IsTrial=False,
                  RoleHeadIconLarge=card, FormationRoleCard=hero)
    official = dict(roleGbId="1108", star=5, texts=[dict(language="en", name="Hiyuki"),
                                                   dict(language="ko", name="히유키")],
                    cardPictureUrl=material + "card.png", illustrationPictureUrl=material + "hero.png")
    pages = {
        "https://api-v2.encore.moe/api/ko/character/1108": requests.Timeout(),
        kuro: reply(json.dumps(dict(code=200, data=[official])).encode()),
        material + "card.png": reply(png("silver")),
        material + "hero.png": reply(png("white")),
        f"{METRIC}/character/1108.json": reply(json.dumps(metric).encode()),
        card: reply(png("cyan")),
        hero: reply(png("teal")),
    }
    calls = replace_responses(monkeypatch, pages)
    url = f"{ART}/wuwa/1108"
    assert register(dashboard, "wuwa", "1108")["name"] == "히유키"
    assert dashboard.get(url + "/icon").content == png("silver")
    assert dashboard.get(url + "/hero").content == png("white")
    assert not any(path.startswith(METRIC) for path in calls)
    pages[material + "hero.png"] = reply(status=404)
    assert register(dashboard, "wuwa", "1108")["hero"]
    assert dashboard.get(url + "/icon").content == png("silver")
    assert dashboard.get(url + "/hero").content == png("teal")
    assert card not in calls
    assert not any(path.startswith(f"{KURO}/introduction/") for path in calls)
    pages[kuro] = requests.ConnectionError()
    assert register(dashboard, "wuwa", "1108")["hero"]
    assert dashboard.get(url + "/icon").content == png("cyan")


def test_wuwa_kuro_weapon_needs_matching_role_guide_and_weapon(dashboard, catalog_pages, monkeypatch):
    del catalog_pages["/api/ko/weapon/21020015"]
    role = dict(roleGbId="1108")
    listings = f"{KURO}/introduction/list?roleGbId=1108"
    guide = f"{KURO}/introduction/info?roleGbId=1108&id=13141"
    icon = "https://guide-res.aki-game.net/introduction/material/b/sword.png"
    topics = [dict(role=role, id=i, texts=[dict(language="ko", introductionName=title)])
              for i, title in [(13000, ""), (13141, "히유키 공략"), (13200, "다른 공략")]]
    topics.insert(0, dict(role=dict(roleGbId="1306"), id=13126,
                          texts=[dict(language="ko", introductionName="아우구스타 공략")]))
    sword = dict(gbId="21020015", star=5, pictureUrl=icon,
                 texts=[dict(language="en", name="Emerald of Genesis"), dict(language="ko", name="천년의 회류")])
    other = dict(sword, gbId="21020086", texts=[dict(language="ko", name="서린 불꽃")])
    data = dict(role=role, id=13141, weapon=dict(items=[other, sword]))

    def ok(payload):
        return reply(json.dumps(dict(code=200, data=payload)).encode())

    pages = {f"{KURO}/role/avatar/list": ok([role, dict(roleGbId="1306")]),
             listings: ok(topics), guide: ok(data), icon: reply(png("green"))}
    calls = replace_responses(monkeypatch, pages)
    assert register(dashboard, "wuwa", "21020015") == dict(name="천년의 회류", rank="5", kind="weapon", hero=False)
    assert [p for p in calls if "/introduction/" in p] == [listings, guide, icon]
    assert not any(p.startswith(METRIC) for p in calls)
    for bad in (dict(data, id=13142), dict(data, role=dict(roleGbId="1306")),
                dict(data, weapon=dict(items=[other]))):
        calls.clear()
        pages[guide] = ok(bad)
        assert dashboard.post(REGISTER, json=dict(game="wuwa", item_id="21020015")).status_code == 502
        assert [p for p in calls if "/introduction/" in p] == [listings, guide]
    assert dashboard.get(f"{ART}/wuwa/21020015/icon").content == png("green")


def test_wuwa_metric_weapon_requires_one_matching_game_id(dashboard, catalog_pages, monkeypatch):
    weapon = dict(ItemId=21010016, WeaponName="청룡의 천장", QualityId=5, Icon="/Game/UI/Blade.Blade")
    icon = f"{METRIC_ART}/Blade.webp"
    path = f"{METRIC}/weapon/21010016.json"
    pages = {path: reply(json.dumps(weapon).encode()), icon: reply(png("grey"))}
    calls = replace_responses(monkeypatch, pages)
    assert register(dashboard, "wuwa", "21010016") == dict(name="청룡의 천장", rank="5", kind="weapon", hero=False)
    for bad in (dict(weapon, ItemId=21010017), dict(weapon, IsTrial=True)):
        calls.clear()
        pages[path] = reply(json.dumps(bad).encode())
        assert dashboard.post(REGISTER, json=dict(game="wuwa", item_id="21010016")).status_code == 502
        assert icon not in calls
    assert dashboard.get(f"{ART}/wuwa/21010016/icon").content == png("grey")


@pytest.mark.parametrize("name,rank", [("다른 인물", 5), ("기염", 4)])
def test_wuwa_cross_source_conflicts_keep_original_icon_only(dashboard, catalog_pages, monkeypatch, name, rank):
    del catalog_pages["/api/ko/character/1404"]["FormationRoleCard"]
    hero = "https://guide-res.aki-game.net/introduction/material/b/hero.png"
    row = dict(roleGbId="1404", star=rank, texts=[dict(language="ko", name=name)], illustrationPictureUrl=hero)
    calls = replace_responses(monkeypatch, {
        "https://guide-server.aki-game.net/role/avatar/list": reply(json.dumps(dict(code=200, data=[row])).encode()),
        hero: reply(png("yellow")),
    })
    assert register(dashboard, "wuwa", "1404") == dict(name="기염", kind="character", rank="5", hero=False)
    assert hero not in calls
    assert dashboard.get(f"{ART}/wuwa/1404/icon").content == png("red")


def test_wuwa_wiki_only_completes_a_known_weapon_after_both_icons_fail(dashboard, catalog_pages, monkeypatch):
    encore = "https://api-v2.encore.moe/resource/Data/Game/UI/T_A.webp"
    metric = f"{METRIC_ART}/T_A.webp"
    wiki = "https://wuthering.wiki"
    detail = wiki + "/weapon_21020015.html"
    image = wiki + "/img/weapon_21020015.png"
    page = ('<title>Emerald of Genesis (21020015)</title>'
            '<img class="icon-weapon" src="/img/weapon_21020015.png" />Rarity: 5-star<br />')
    pages = {
        f"{METRIC}/weapon/21020015.json": reply(json.dumps(catalog_pages["/api/ko/weapon/21020015"]).encode()),
        metric: reply(png("orange")),
        detail: reply(page.encode()),
        image: reply(png("gold")),
    }
    calls = replace_responses(monkeypatch, pages)
    url = f"{ART}/wuwa/21020015/icon"
    pages[encore] = reply(status=503)
    register(dashboard, "wuwa", "21020015")
    assert dashboard.get(url).content == png("orange")
    del catalog_pages["/api/ko/character/1404"]["FormationRoleCard"]
    assert not register(dashboard, "wuwa", "1404")["hero"]
    assert dashboard.post(REGISTER, json=dict(game="wuwa", item_id="21029999")).status_code == 502
    assert not any(p.startswith(wiki) for p in calls)

    pages[metric] = reply(b"broken")
    for original, replacement in [
        ("(21020015)", "(21020016)"), ("21020015.png", "21020016.png"), ("5-star", "4-star"),
        ("/img/", "https://other.invalid/img/"), ("</title>", "</title><title>Other (21020016)</title>"),
    ]:
        calls.clear()
        pages[detail] = reply(page.replace(original, replacement).encode())
        assert dashboard.post(REGISTER, json=dict(game="wuwa", item_id="21020015")).status_code == 502
        assert [p for p in calls if p.startswith(wiki)] == [detail]
        assert dashboard.get(url).content == png("orange")
    calls.clear()
    pages[detail] = reply(page.encode())
    assert register(dashboard, "wuwa", "21020015") == dict(name="천년의 회류", rank="5", kind="weapon", hero=False)
    assert [p for p in calls if p in (encore, metric) or p.startswith(wiki)] == [
        encore, metric, detail, image,
    ]
    assert dashboard.get(url).content == png("gold")


def test_wuwa_missing_weapon_icon_field_preserves_name_for_wiki(dashboard, catalog_pages, monkeypatch):
    del catalog_pages["/api/ko/weapon/21020015"]["Icon"]
    wiki = "https://wuthering.wiki"
    replace_responses(monkeypatch, {
        wiki + "/weapon_21020015.html": reply(
            b'<title>Emerald of Genesis (21020015)</title>'
            b'<img class="icon-weapon" src="/img/weapon_21020015.png" />Rarity: 5-star<br />'),
        wiki + "/img/weapon_21020015.png": reply(png("gold")),
    })
    assert register(dashboard, "wuwa", "21020015") == dict(name="천년의 회류", rank="5", kind="weapon", hero=False)
    assert dashboard.get(f"{ART}/wuwa/21020015/icon").content == png("gold")


def test_wuwa_missing_character_icon_field_keeps_encore_art(dashboard, catalog_pages, monkeypatch):
    del catalog_pages["/api/ko/character/1404"]["RoleHeadIconLarge"]
    base = "https://guide-res.aki-game.net/introduction/material/jiyan/"
    row = dict(roleGbId="1404", star=5, texts=[dict(language="ko", name="기염")],
               cardPictureUrl=base + "card.png", illustrationPictureUrl=base + "hero.png")
    calls = replace_responses(monkeypatch, {
        "https://guide-server.aki-game.net/role/avatar/list": reply(json.dumps(dict(code=200, data=[row])).encode()),
        base + "card.png": reply(png("gold")),
        base + "hero.png": reply(png("white")),
    })
    assert register(dashboard, "wuwa", "1404")["hero"]
    assert dashboard.get(f"{ART}/wuwa/1404/icon").content == png("gold")
    assert dashboard.get(f"{ART}/wuwa/1404/hero").content == png("blue")
    assert base + "hero.png" not in calls


@pytest.mark.parametrize("item_id,name,pc", [
    ("1025", "토로로", "TOLOLO_c0dc0fc80f.png"),
    ("1043", "페이", "roles-img-Faye_c4c1e8dc40.png"),
    ("1062", "루이스", "roles-img-Lewis-pc.png"),
])
def test_gfl2_older_slides_match_the_pc_illustration_only(
    dashboard, catalog_pages, monkeypatch, item_id, name, pc,
):
    catalog_pages["gfl2-client"][item_id] = (name, "character", "5", None)
    catalog_pages["/kr/roleinfo/allroles.html"][item_id] = name
    mobile = f"{ROLES}/TOLOLO_1234567890.png"
    page = detail({"다른 인형": "roles-img-Other_pc.png"}) + (
        f'<div class="swiper-slide swiper-slide1"><div class="role-name">{name}</div>'
        f'<div class="des-right"><img class="uk-hidden@m" src="{mobile}" />'
        f'<img class="uk-visible@m ppcc" src="{ROLES}/{pc}" /></div></div>')
    calls = replace_responses(monkeypatch, {
        DETAIL: reply(page.encode()), f"{ROLES}/{pc}": reply(png("gold")),
        f"{ROLES}/allroles-roles-{item_id}.png": reply(png("pink")),
    })
    assert register(dashboard, "gfl2", item_id)["hero"]
    assert dashboard.get(f"{ART}/gfl2/{item_id}/hero").content == png("gold")
    assert mobile not in calls and not any("Other" in url for url in calls)


def test_gfl2_desktop_outage_uses_same_slide_full_image_and_separate_portrait(
    dashboard, catalog_pages, monkeypatch,
):
    catalog_pages["gfl2-client"]["1025"] = ("토로로", "character", "5", "Item_Icon_Gun_TololoSSR")
    catalog_pages["/kr/roleinfo/allroles.html"]["1025"] = "토로로"
    pc, full, head = (f"{ROLES}/{file}" for file in (
        "TOLOLO_c0dc0fc80f.png", "ilus-TOLOLO_e38dd461a0.png", "head-TOLOLO.png"))
    page = (f'<div class="swiper-slide swiper-slide0"><div class="role-name">토로로</div>'
            f'<div class="header-div full-img" data-src="{full}"></div>'
            f'<div class="head-img"><img src="{head}" /></div>'
            f'<div class="des-right"><img class="uk-visible@m" src="{pc}" /></div></div>')
    calls = replace_responses(monkeypatch, {
        DETAIL: reply(page.encode()), pc: reply(status=503), full: reply(png("gold")), head: reply(png("green")),
    })
    assert register(dashboard, "gfl2", "1025")["hero"]
    assert dashboard.get(f"{ART}/gfl2/1025/icon").content == png("green")
    assert dashboard.get(f"{ART}/gfl2/1025/hero").content == png("gold")
    assert calls.index(pc) < calls.index(full)
    assert not any(source in url for url in calls for source in RETIRED)


@pytest.mark.parametrize("page", [
    detail({"다른 인형": "roles-img-Other_pc.png"}),
    detail({"보이마스티나": "roles-img-First_pc.png"}) + detail({"보이마스티나": "roles-img-Other_pc.png"}),
    detail({"보이마스티나": "roles-img-Other_pc.png"}).replace(ROLES, "https://example.invalid"),
    detail({"보이마스티나": "OTHER_1234567890.png"}).replace("ppcc", "uk-hidden@m"),
])
def test_gfl2_unmatched_ambiguous_external_or_mobile_slides_do_not_supply_art(
    dashboard, catalog_pages, monkeypatch, page,
):
    catalog_pages["gfl2-client"]["1066"] = ("보이마스티나", "character", "5", None)
    calls = replace_responses(monkeypatch, {DETAIL: reply(page.encode())})
    assert not register(dashboard, "gfl2", "1066")["hero"]
    assert dashboard.get(f"{ART}/gfl2/1066/hero").status_code == 404
    assert set(calls) == {ROSTER, DETAIL, f"{ROLES}/allroles-roles-1066.png"}


def test_gfl2_client_table_names_doll_and_official_pages_supply_icon_and_full_art(
    dashboard, catalog_pages, monkeypatch,
):
    catalog_pages["gfl2-client"]["1080"] = ("아스테리아", "character", "5", "Item_Icon_Gun_AsteriaSSR")
    catalog_pages["/kr/roleinfo/allroles.html"]["1080"] = "아스테리아(공식)"
    catalog_pages["/kr/roleinfo/"]["아스테리아(공식)"] = "roles-img-Asteria_pc.png"
    card, full = f"{ROLES}/allroles-roles-1080.png", f"{ROLES}/roles-img-Asteria_pc.png"
    half = f"{TSUN}/portrait/Avatar_Half_AsteriaSSR.png"
    pages = {card: reply(png("pink")), full: reply(png("gold")), half: reply(png("white"))}
    calls = replace_responses(monkeypatch, pages)
    url = f"{ART}/gfl2/1080"
    # 공식 표기가 달라도 이름은 표를 따르고, 같은 게임 ID 카드의 그림을 쓴다.
    assert register(dashboard, "gfl2", "1080") == dict(name="아스테리아", rank="5", kind="character", hero=True)
    assert dashboard.get(url + "/icon").content == png("pink")
    assert dashboard.get(url + "/hero").content == png("gold")
    assert half not in calls and calls.count(ROSTER) == 1 and calls.count(DETAIL) == 1
    assert not any(source in p for p in calls for source in RETIRED)

    # 공식 명부가 빠져도 기존 전신을 반신상으로 대체하지 않는다.
    del catalog_pages["/kr/roleinfo/allroles.html"]["1080"]
    pages[card] = reply(status=404)
    head = f"{TSUN}/avatar/Avatar_Head_AsteriaSSR.png"
    pages[head] = reply(png("blue"))
    calls.clear()
    assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="1080")).status_code == 502
    assert dashboard.get(url + "/icon").content == png("pink")
    assert dashboard.get(url + "/hero").content == png("gold")
    assert head in calls and full not in calls and half not in calls
    assert not any(source in p for p in calls for source in RETIRED)

    # 아이콘 키 형식이 다르면 TsunCloud 대체만 건너뛴다.
    catalog_pages["gfl2-client"]["1080"] = ("아스테리아", "character", "5", "Avatar_Head_AsteriaSSR")
    calls.clear()
    assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="1080")).status_code == 502
    assert half not in calls


def test_gfl2_official_list_pending_uses_only_verified_head(dashboard, catalog_pages, monkeypatch):
    del catalog_pages["/kr/roleinfo/allroles.html"]["1066"]
    head = f"{TSUN}/avatar/Avatar_Head_VoymastinaSSR.png"
    calls = replace_responses(monkeypatch, {head: reply(png("orange", (128, 128)))})
    assert not register(dashboard, "gfl2", "1066")["hero"]
    assert dashboard.get(f"{ART}/gfl2/1066/icon").content == png("orange", (128, 128))
    assert dashboard.get(f"{ART}/gfl2/1066/hero").status_code == 404
    assert [url for url in calls if url.endswith(".png")] == [head]


def test_gfl2_weapon_icon_uses_client_icon_key_on_tsuncloud(dashboard, catalog_pages, catalog_dir, monkeypatch):
    icon = f"{TSUN}/weapon/Weapon_Asteria_5_256.png"
    catalog_pages["gfl2-client"]["10803"] = ("참회의 나침반", "weapon", "5", "Weapon_Asteria_5")
    calls = replace_responses(monkeypatch, {icon: reply(png("gold"))})
    assert register(dashboard, "gfl2", "10803") == dict(name="참회의 나침반", rank="5", kind="weapon", hero=False)
    assert dashboard.get(f"{ART}/gfl2/10803/icon").content == png("gold")
    # 무기는 공식 명부·상세 페이지를 읽지 않는다.
    assert calls == [icon]
    for key in (None, "Item_Icon_Gun_AsteriaSSR"):
        catalog_pages["gfl2-client"]["10804"] = ("다른 장비", "weapon", "5", key)
        calls.clear()
        assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="10804")).status_code == 502
        assert not calls
    assert not (catalog_dir / "gfl2" / "10804.zip").exists()


@pytest.mark.parametrize("key", ["Weapon_AK-Alfa_3", "Weapon_QBZ-191_4", "Weapon_SPAS-12_4"])
def test_gfl2_weapon_icon_keeps_interior_hyphen(dashboard, catalog_pages, monkeypatch, key):
    icon = f"{TSUN}/weapon/{key}_256.png"
    catalog_pages["gfl2-client"]["10002"] = ("극비 문서", "weapon", key[-1], key)
    calls = replace_responses(monkeypatch, {icon: reply(png("blue"))})
    assert not register(dashboard, "gfl2", "10002")["hero"]
    assert dashboard.get(f"{ART}/gfl2/10002/icon").content == png("blue")
    assert calls == [icon]


def test_gfl2_rejects_malformed_keys_before_any_request(monkeypatch):
    from src.core.gacha_catalog_sources import _get

    calls = replace_responses(monkeypatch, {})
    for malformed in ("-Alpha", "Alpha-", "A--B", "A-_B", "A/../B", "A%2fB", "A?B", "x" * 122):
        with pytest.raises(ValueError):
            _get(f"{TSUN}/weapon/Weapon_{malformed}_256.png", image=True)
    with pytest.raises(ValueError):
        _get(f"{TSUN}/avatar/Avatar_Head_Asteria-SSR.png", image=True)
    assert not calls


def test_gfl2_without_client_table_holds_registration_without_requests(
    dashboard, catalog_pages, catalog_dir, monkeypatch,
):
    from src.core import gfl2_table

    monkeypatch.setattr(gfl2_table, "read_items", lambda: None)
    calls = replace_responses(monkeypatch, {})
    # 공개 출처에는 등급이 없으므로 명부 카드의 이름·그림만으로 등록하지 않는다.
    for item_id in ("1066", "10002"):
        assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id=item_id)).status_code == 502
    assert not calls
    assert not catalog_dir.exists()


def test_conflicting_or_unmatched_catalog_entries_are_not_registered(catalog_pages, catalog_dir):
    from src.core.gacha_catalog import register_catalog_item

    catalog_pages["/api/ko/character/1404"]["Id"] = 1405
    catalog_pages["/zzz/avatars.json"]["1191"]["Rarity"] = 5
    catalog_pages["/zzz/avatars.json"]["14119"] = {"Rarity": 4}
    for game, item_id in (("wuwa", "1404"), ("zzz", "1191"), ("zzz", "14119"), ("gfl2", "28363")):
        with pytest.raises(LookupError):
            register_catalog_item(game, item_id)
    assert not catalog_dir.exists()


def test_public_provider_restricts_addresses_redirects_and_size(monkeypatch):
    from src.core.gacha_catalog_sources import _get

    for url in ("https://example.invalid/image.png", "https://enka.network/other/file.png",
                "https://static.nanoka.cc/assets/zzz/IconRole46.webp?uid=1",
                "https://wuwatracker.com/api/character-icons/file/hiyuki.webp",
                "https://wuwatracker.com/api/character-portraits/file/hiyuki.png",
                "https://wuwatracker.com/api/weapon-icons/file/emerald.webp",
                "https://api-v2.encore.moe/resource/Data/Game/../secret.webp",
                "https://guide-res.aki-game.net/other/card.png",
                "https://raw.githubusercontent.com/another/repo/main/icon.webp",
                f"{TSUN}/unverified/art.png", f"{TSUN}/avatar/Avatar_Body_AsteriaSSR.png",
                f"{ROLES}/../image.png", f"{ROLES}/roles-img-Asteria_pc.png?v=1", f"{ROLES}/head-Asteria.png?bad=1",
                # 도감에서 제외한 소녀전선2 그림 출처
                "https://cdn.exilium.xyz/dolls/Avatar_Half_AsteriaSSR.webp",
                "https://gf2kr.github.io/assets/img/dolls/asteria.webp",
                "https://raw.githubusercontent.com/Infernal-Crack-LED/gfl2-team-builder/main/web/public/a.webp"):
        with pytest.raises(ValueError):
            _get(url, image=True)
    for url in ("https://api-v2.encore.moe/api/ko/character/1404/private",
                "https://wuwatracker.com/ko/characters", "https://wuwatracker.com/ko/weapons",
                f"{KURO}/introduction/list?roleGbId=1108&uid=1",
                f"{KURO}/introduction/info?roleGbId=1108&id=13141&uid=1",
                f"{METRIC}/character/1404.json?uid=1", f"{METRIC}/weapon/01000001.json",
                f"{METRIC}/weapon/../21020015.json", f"{METRIC}/other/1404.json",
                f"{DETAIL}?role=62", "https://exilium.xyz/ko/doll", "https://exilium.xyz/ko/weapon",
                "https://raw.githubusercontent.com/gf2kr/gf2kr.github.io/main/assets/js/data.js",
                "https://raw.githubusercontent.com/Infernal-Crack-LED/gfl2-team-builder/main/data/dolls.json",
                "https://wiki.gfl.tsuncloud.com/dolls", "https://wiki.gfl.tsuncloud.com/weapons"):
        with pytest.raises(ValueError):
            _get(url)

    url = ROSTER
    response = reply(status=302)
    monkeypatch.setattr(requests.Session, "get", lambda *args, **kwargs: response)
    with pytest.raises(requests.HTTPError):
        _get(url)
    response = reply()
    response.headers["Content-Length"] = str(8 * 1024 * 1024 + 1)
    with pytest.raises(ValueError):
        _get(f"{ROLES}/allroles-roles-1080.png", image=True)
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
