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
METRIC = "https://raw.githubusercontent.com/WuwaMetric/WuwaMetric-Data/main/ko-kr"
METRIC_ART = "https://api.encore.moe/resource/Data/Game/UI"
KURO = "https://guide-server.aki-game.net"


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


def test_repeated_registration_failure_and_offline_reopen(dashboard, catalog_dir, catalog_pages, monkeypatch):
    from src.core import gacha_catalog

    doll = catalog_pages["/ko/doll"]["dollsData"][0]
    item = dict(icon=png("purple"), hero=png("yellow"))
    meta = dict(name="보이마스티나", kind="character", rank="5", hero=True)
    url = f"{ART}/gfl2/1066"
    for _ in range(2):
        assert register(dashboard, "gfl2", "1066") == meta
    archive, = catalog_dir.rglob("*.zip")
    saved = archive.read_bytes()
    for field in ("avatar_rate_up", "avatar_half"):
        with monkeypatch.context() as patch:
            calls = replace_responses(patch, {doll[field]: reply(b"broken")})
            assert dashboard.post(REGISTER, json={"game": "gfl2", "item_id": "1066"}).status_code == 502
            assert doll[field] in calls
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


def rsc_page(objects):
    data = json.dumps([1, "7:" + json.dumps(objects, separators=(",", ":")) + "\n"])
    return f"<script>self.__next_f.push({data})</script>".encode()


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
    gfl = "https://cdn.exilium.xyz/dolls"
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
        "role_square_avatar_1191.png": "pink", "IconRole21.png": "gold", "Weapon_S_1191.png": "cyan",
        "role_square_avatar_1401.png": "pink", "IconRoleCircle46.png": "orange",
        "IconRole46.png": "gold", "IconRole46.webp": "lime",
        "Avatar_Head_VoymastinaSSRUP.webp": "purple", "Avatar_Half_VoymastinaSSR.webp": "yellow",
        "Weapon_BpSMGssr001_5.webp": "brown",
    }

    def get(session, url, **options):
        check_public_request(session, url, options)
        if url.endswith((".png", ".webp")):
            return reply(png(icons[url.rsplit("/", 1)[-1]]))
        path = next((key for key in pages if url.endswith(key)), None)
        if not path:
            return reply(status=404)
        if path.startswith("/ko/"):
            return reply(rsc_page(pages[path]))
        return reply(json.dumps(pages[path]).encode())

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


def test_gfl2_doll_fallbacks_check_game_id_and_names(dashboard, catalog_pages, monkeypatch):
    korean = "https://raw.githubusercontent.com/gf2kr/gf2kr.github.io/main/assets/js/data.js"
    korea_icon = "https://gf2kr.github.io/assets/img/dolls/voymastina.webp"
    official = "https://gf2.haoplay.com/kr/roleinfo/allroles.html"
    icon = "https://res.17996cdn.net/gf2/kr/images/home/roles/allroles-roles-1066.png"
    wiki = "https://wiki.gfl.tsuncloud.com/dolls"
    half = "https://planner.gfl.tsuncloud.com/v1/gfl2-global/icons/portrait/Avatar_Half_VoymastinaSSR.png"
    doll = dict(gunId=1066, rarity="Elite", nameKo="보이마스티나", slug="voymastina",
                nameEn="Voymastina", img="assets/img/dolls/voymastina.webp")
    card = (f'<a href="?role=45"><img src="{icon}">'
            '<div class="allroles-roles-name-name-div nowrap">보이마스티나<div></div></div></a>')
    pages = {
        korean: reply(("window.GF2_DATA = " + json.dumps({"dolls": [doll]}) + ";").encode()),
        korea_icon: reply(png("green")),
        official: reply(card.encode()),
        icon: reply(png("gold")),
        wiki: reply(f'<a href="/dolls/voymastina"><img src="{half}" alt="Voymastina"/></a>'.encode()),
        half: reply(png("white")),
    }
    calls = replace_responses(monkeypatch, pages)
    original = catalog_pages["/ko/doll"]["dollsData"].pop()
    url = f"{ART}/gfl2/1066"
    assert register(dashboard, "gfl2", "1066") == dict(name="보이마스티나", rank="5", kind="character", hero=True)
    assert dashboard.get(url + "/icon").content == png("green")
    assert dashboard.get(url + "/hero").content == png("white")
    assert official not in calls

    del original["avatar_rate_up"]
    catalog_pages["/ko/doll"]["dollsData"].append(original)
    pages[korea_icon] = reply(status=404)
    calls.clear()
    assert register(dashboard, "gfl2", "1066")["hero"]
    assert dashboard.get(url + "/icon").content == png("gold")
    assert dashboard.get(url + "/hero").content == png("yellow")
    assert half not in calls
    pages[official] = reply(card.replace("보이마스티나", "다른 인형").encode())
    calls.clear()
    assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="1066")).status_code == 502
    assert icon not in calls
    assert dashboard.get(url + "/icon").content == png("gold")


def test_gfl2_recent_doll_uses_official_card_with_team_builder_rank(dashboard, catalog_pages, monkeypatch):
    official = "https://gf2.haoplay.com/kr/roleinfo/allroles.html"
    team = "https://raw.githubusercontent.com/Infernal-Crack-LED/gfl2-team-builder/main/data/dolls.json"
    icon = "https://res.17996cdn.net/gf2/kr/images/home/roles/allroles-roles-1080.png"
    card = (f'<a href="?role=60"><img src="{icon}">'
            '<div class="allroles-roles-name-name-div nowrap">아스테리아<div></div></div></a>')
    doll = dict(gunDataId=1080, name="Asteria", rarity="Elite", regionTag="cn", preview=False)
    pages = {
        official: reply(card.encode()),
        team: reply(json.dumps({"syncedAt": "x", "dolls": [doll]}).encode()),
        icon: reply(png("gold")),
    }
    calls = replace_responses(monkeypatch, pages)
    url = f"{ART}/gfl2/1080"
    assert register(dashboard, "gfl2", "1080") == dict(name="아스테리아", rank="5", kind="character", hero=False)
    assert dashboard.get(url + "/icon").content == png("gold")
    assert calls.count(official) == 1 and calls.count(team) == 1

    # 기존 도감에서 확인되는 인형은 편성 도구를 읽지 않는다.
    calls.clear()
    assert register(dashboard, "gfl2", "1066")["name"] == "보이마스티나"
    assert team not in calls

    # 편성 도구에 없거나 미리보기·다른 등급 체계인 인형은 등록을 보류한다.
    for row in (dict(doll, gunDataId=1081), dict(doll, preview=True), dict(doll, rarity="Retired")):
        pages[team] = reply(json.dumps({"dolls": [row]}).encode())
        assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="1080")).status_code == 502
    assert dashboard.get(url + "/icon").content == png("gold")


def test_gfl2_weapon_icon_accepts_cn_release_and_keeps_rank_check(dashboard, catalog_pages, monkeypatch):
    room = "https://raw.githubusercontent.com/Infernal-Crack-LED/gfl2-team-builder/main"
    path = "/game-assets/weapons/compass-of-repentance.webp"
    elite = dict(gunWeaponDataId=10803, rarity="Elite", preview=False, regionTag="cn",
                 name="Compass of Repentance", imageUrl=path)
    pages = {room + "/web/public" + path: reply(png("gold"))}
    replace_responses(monkeypatch, pages)
    data = catalog_pages["/ko/weapon"]
    data["messages"]["WEAPON_10803"] = "참회의 나침반"
    data["weaponsData"].append(dict(id=10803, name="1", rarity=5))
    retired = dict(elite, gunWeaponDataId=10801, rarity="Retired", imageUrl="/game-assets/weapons/retired.webp")
    data["messages"]["WEAPON_10801"] = "퇴역 장비"
    data["weaponsData"].append(dict(id=10801, name="2", rarity=4))
    pages[room + "/data/weapons.json"] = reply(json.dumps({"weapons": [elite, retired]}).encode())
    assert register(dashboard, "gfl2", "10803") == dict(name="참회의 나침반", rank="5", kind="weapon", hero=False)
    assert dashboard.get(f"{ART}/gfl2/10803/icon").content == png("gold")
    # Retired(3성)는 기본 도감 등급과 다르면 예외 없이 보류한다.
    assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="10801")).status_code == 502
    pages[room + "/data/weapons.json"] = reply(json.dumps({"weapons": [dict(elite, preview=True)]}).encode())
    data["messages"]["WEAPON_10803"] = "참회의 나침반"
    assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="10803")).status_code == 502


def test_gfl2_client_table_names_items_and_public_sources_supply_only_art(
    dashboard, catalog_pages, catalog_dir, monkeypatch,
):
    from src.core import gfl2_table

    monkeypatch.setattr(gfl2_table, "read_items", lambda: {
        "1080": ("아스테리아", "character", "5"), "10803": ("참회의 나침반", "weapon", "5"),
        "1066": ("보이마스티나", "character", "4"),
    })
    room = "https://raw.githubusercontent.com/Infernal-Crack-LED/gfl2-team-builder/main"
    official = "https://gf2.haoplay.com/kr/roleinfo/allroles.html"
    role = "https://res.17996cdn.net/gf2/kr/images/home/roles/allroles-roles-1080.png"
    path = "/game-assets/weapons/compass-of-repentance.webp"
    weapon = dict(gunWeaponDataId=10803, rarity="Elite", preview=False, regionTag="cn",
                  name="Compass of Repentance", imageUrl=path)
    card = (f'<a href="?role=60"><img src="{role}">'
            '<div class="allroles-roles-name-name-div nowrap">아스테리아(공식)<div></div></div></a>')
    pages = {
        room + "/data/weapons.json": reply(json.dumps({"weapons": [weapon]}).encode()),
        room + "/web/public" + path: reply(png("gold")),
        official: reply(card.encode()),
        room + "/data/dolls.json": reply(json.dumps({"dolls": [
            dict(gunDataId=1080, rarity="Elite", preview=False)]}).encode()),
        role: reply(png("pink")),
    }
    replace_responses(monkeypatch, pages)
    # EXILIUM에 한국어 이름이 없는 장비도 표의 이름·등급과 기존 장비 그림 출처로 등록한다.
    catalog_pages["/ko/weapon"]["weaponsData"].append(dict(id=10803, name="1", rarity=5))
    assert register(dashboard, "gfl2", "10803") == dict(name="참회의 나침반", rank="5", kind="weapon", hero=False)
    assert dashboard.get(f"{ART}/gfl2/10803/icon").content == png("gold")
    # 공개 출처의 표기가 달라도 같은 게임 ID의 그림은 쓰고 이름은 표를 따른다.
    assert register(dashboard, "gfl2", "1080") == dict(name="아스테리아", rank="5", kind="character", hero=False)
    assert dashboard.get(f"{ART}/gfl2/1080/icon").content == png("pink")
    # 표와 등급이 다른 공개 자료의 그림은 쓰지 않는다.
    assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="1066")).status_code == 502
    assert not (catalog_dir / "gfl2" / "1066.zip").exists()


def test_gfl2_weapon_uses_only_matching_art_with_korean_translation(dashboard, catalog_pages, monkeypatch):
    wiki = "https://wiki.gfl.tsuncloud.com/weapons"
    icon = "https://planner.gfl.tsuncloud.com/v1/gfl2-global/icons/weapon/Weapon_BpSMGssr001_5_256.png"
    room = "https://raw.githubusercontent.com/Infernal-Crack-LED/gfl2-team-builder/main"
    path = "/game-assets/weapons/classified.webp"
    equipment = dict(gunWeaponDataId=10002, rarity="Elite", preview=False,
                     regionTag="en", name="Classified", imageUrl=path)
    pages = {
        wiki: reply(rsc_page({"rows": [dict(id=10002, rank=5, icon=icon)]})),
        icon: reply(png("green")),
        room + "/data/weapons.json": reply(json.dumps({"weapons": [equipment]}).encode()),
        room + "/web/public" + path: reply(png("gold")),
    }
    calls = replace_responses(monkeypatch, pages)
    data = catalog_pages["/ko/weapon"]
    del data["weaponsData"][0]["image"]
    url = f"{ART}/gfl2/10002"
    assert register(dashboard, "gfl2", "10002") == dict(name="극비 문서", rank="5", kind="weapon", hero=False)
    assert dashboard.get(url + "/icon").content == png("green")
    assert not any(p.startswith(room) for p in calls)
    assert not any("gf2kr" in p or "haoplay" in p or p.endswith("/dolls") for p in calls)
    pages[wiki] = reply(rsc_page({"rows": [dict(id=10002, rank=4, icon=icon)]}))
    calls.clear()
    assert register(dashboard, "gfl2", "10002")["name"] == "극비 문서"
    assert dashboard.get(url + "/icon").content == png("gold")
    assert icon not in calls
    del data["messages"]["WEAPON_10002"]
    calls.clear()
    assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="10002")).status_code == 502
    assert not any(p.endswith((".png", ".webp")) for p in calls)
    assert dashboard.get(url).json()["name"] == "극비 문서"


def test_gfl2_secondary_sources_cannot_resolve_ambiguous_ids_or_untranslated_weapons(
    dashboard, catalog_pages, catalog_dir, monkeypatch,
):
    doll = dict(gunId=1066, rarity="Elite", nameKo="보이마스티나", slug="voymastina",
                nameEn="Voymastina", img="assets/img/dolls/voymastina.webp")
    catalog = catalog_pages["/ko/weapon"]
    catalog["messages"].update(WEAPON_1066="다른 장비", WEAPON_10002="WEAPON_10002")
    catalog["weaponsData"].append(dict(catalog["weaponsData"][0], id=1066))
    icon = "https://planner.gfl.tsuncloud.com/v1/gfl2-global/icons/weapon/Weapon_BpSMGssr001_5_256.png"
    calls = replace_responses(monkeypatch, {
        "https://raw.githubusercontent.com/gf2kr/gf2kr.github.io/main/assets/js/data.js":
            reply(("window.GF2_DATA = " + json.dumps({"dolls": [doll]}) + ";").encode()),
        "https://gf2kr.github.io/assets/img/dolls/voymastina.webp": reply(png("green")),
        "https://wiki.gfl.tsuncloud.com/weapons":
            reply(rsc_page({"rows": [dict(id=10002, rank=5, name="Classified", icon=icon)]})),
        icon: reply(png("gold")),
    })
    for item_id in ("1066", "10002"):
        assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id=item_id)).status_code == 502
    assert "https://wiki.gfl.tsuncloud.com/weapons" not in calls
    assert not any(p.endswith("/data/weapons.json") for p in calls)
    # 인형 이름이 번역되지 않았어도 기본 도감의 등급과 다른 인형을 수용하지 않는다.
    catalog["weaponsData"].pop()
    catalog_pages["/ko/doll"]["messages"]["DOLL_1066"] = "DOLL_1066"
    catalog_pages["/ko/doll"]["dollsData"][0]["rarity"] = 4
    assert dashboard.post(REGISTER, json=dict(game="gfl2", item_id="1066")).status_code == 502
    assert not any(p.endswith((".png", ".webp")) for p in calls)
    assert not catalog_dir.exists()


def test_conflicting_or_unmatched_catalog_entries_are_not_registered(catalog_pages, catalog_dir):
    from src.core.gacha_catalog import register_catalog_item

    catalog_pages["/api/ko/character/1404"]["Id"] = 1405
    catalog_pages["/zzz/avatars.json"]["1191"]["Rarity"] = 5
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
                "https://static.nanoka.cc/assets/zzz/IconRole46.webp?uid=1",
                "https://wuwatracker.com/api/character-icons/file/hiyuki.webp",
                "https://wuwatracker.com/api/character-portraits/file/hiyuki.png",
                "https://wuwatracker.com/api/weapon-icons/file/emerald.webp",
                "https://api-v2.encore.moe/resource/Data/Game/../secret.webp",
                "https://guide-res.aki-game.net/other/card.png",
                "https://raw.githubusercontent.com/another/repo/main/icon.webp",
                "https://planner.gfl.tsuncloud.com/v1/gfl2-global/icons/unverified/art.png",
                "https://cdn.exilium.xyz/dolls/../image.png", "https://cdn.exilium.xyz/a.png?uid=1"):
        with pytest.raises(ValueError):
            _get(url, image=True)
    for url in ("https://api-v2.encore.moe/api/ko/character/1404/private",
                "https://wuwatracker.com/ko/characters", "https://wuwatracker.com/ko/weapons",
                f"{KURO}/introduction/list?roleGbId=1108&uid=1",
                f"{KURO}/introduction/info?roleGbId=1108&id=13141&uid=1",
                f"{METRIC}/character/1404.json?uid=1", f"{METRIC}/weapon/01000001.json",
                f"{METRIC}/weapon/../21020015.json", f"{METRIC}/other/1404.json"):
        with pytest.raises(ValueError):
            _get(url)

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
