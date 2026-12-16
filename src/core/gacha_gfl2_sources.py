"""소녀전선2의 한국어 인형 도감과 ID로 확인할 수 있는 대체 그림."""

import json
import re
from html import unescape

from src.core import gfl2_table


_KOREAN = "https://raw.githubusercontent.com/gf2kr/gf2kr.github.io/main/assets/js/data.js"
_OFFICIAL = "https://gf2.haoplay.com/kr/roleinfo/allroles.html"
_DOLLS = "https://wiki.gfl.tsuncloud.com/dolls"
_WEAPONS = "https://wiki.gfl.tsuncloud.com/weapons"
_ROOM = "https://raw.githubusercontent.com/Infernal-Crack-LED/gfl2-team-builder/main"
_EQUIPMENT = f"{_ROOM}/data/weapons.json"
_TEAM = f"{_ROOM}/data/dolls.json"

_DOLL_ICON = "https://gf2kr.github.io/assets/img/dolls/"
_ROLE = "https://res.17996cdn.net/gf2/kr/images/home/roles/allroles-roles-"
_WIKI = "https://planner.gfl.tsuncloud.com/v1/gfl2-global/icons/"
_WEAPON_ICON = f"{_ROOM}/web/public/game-assets/weapons/"
IMAGE_PREFIXES = (_DOLL_ICON, _ROLE, _WIKI + "portrait/", _WIKI + "weapon/", _WEAPON_ICON)
_RANKS = {"Elite": 5, "Standard": 4, "Retired": 3}


def client_item(item_id, catalogs):
    """설치된 한국판 클라이언트 표의 (이름, 종류, 등급). 한 보완 회차에서 표를 한 번만 확인한다."""
    if "gfl2-client" not in catalogs:
        catalogs["gfl2-client"] = gfl2_table.read_items()
    return (catalogs["gfl2-client"] or {}).get(item_id)


def allows_metadata(url):
    return url in (_KOREAN, _OFFICIAL, _DOLLS, _WEAPONS, _EQUIPMENT, _TEAM)


def _korean_dolls(url):
    from src.core.gacha_catalog_sources import _get, _unique

    text = _get(url).decode("utf-8-sig")
    # 스크립트를 실행하지 않고 도감 객체만 읽는다.
    data = text.split("window.GF2_DATA =", 1)[1].lstrip()
    return json.JSONDecoder(object_pairs_hook=_unique).raw_decode(data)[0]["dolls"]


def _exilium(item_id, catalogs, collection):
    from src.core.gacha_catalog_sources import _one

    # 기본 도감에서 종류가 중복된 ID는 보조 자료로 임의 해소하지 않는다.
    matches = []
    for kind in ("doll", "weapon"):
        if data := catalogs.get(kind):
            rows, messages = data
            matches.extend((kind, r, messages) for r in rows if str(r["id"]) == item_id)
    if not matches:
        return None
    kind, row, messages = _one(matches)
    if kind == collection:
        key = f"{kind.upper()}_{item_id}"
        name = messages.get(key)
        return row, name if name and name != key else None
    return None


def _doll(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _one

    if _exilium(item_id, catalogs, "weapon"):
        return None
    rows = _catalog(catalogs, _korean_dolls, _KOREAN)
    doll = _one([r for r in rows if str(r["gunId"]) == item_id])
    if (doll.get("preview") or not re.fullmatch("[a-z0-9-]+", doll["slug"])
            or not doll["nameKo"].strip() or doll["nameKo"] == f"DOLL_{item_id}"
            or doll["rarity"] not in ("Elite", "Standard")):
        return None
    original = _exilium(item_id, catalogs, "doll")
    if original and str(original[0]["rarity"]) != str(_RANKS[doll["rarity"]]):
        return None
    return doll


def _gf2kr(item_id, catalogs):
    doll = _doll(item_id, catalogs)
    if not doll:
        return None
    file = doll["slug"] + ".webp"
    icons = (_DOLL_ICON + file,) if doll.get("img") == "assets/img/dolls/" + file else ()
    return doll["nameKo"], "character", _RANKS[doll["rarity"]], icons, ()


def _anchors(url):
    from src.core.gacha_catalog_sources import _get

    return re.findall(r'<a\b([^>]*)>(.*?)</a>', _get(url).decode("utf-8-sig"), re.DOTALL)


def _portrait(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _one

    doll = _doll(item_id, catalogs)
    if not doll:
        return None
    # 위키의 주소는 게임 ID가 아니다. 같은 인형의 슬러그와 영문명이 모두 맞아야 한다.
    cards = _catalog(catalogs, _anchors, _DOLLS)
    card = _one([body for attrs, body in cards if f'href="/dolls/{doll["slug"]}"' in attrs])
    image = _one([tag for tag in re.findall(r"<img\b[^>]+>", card)
                  if f'alt="{doll["nameEn"]}"' in unescape(tag)])
    url = _one(re.findall(r'\bsrc="([^"]+)"', image))
    if not url.startswith(_WIKI + "portrait/Avatar_Half_") or not url.endswith(".png"):
        return None
    original = _exilium(item_id, catalogs, "doll")
    if original and (half := original[0].get("avatar_half")):
        if half.rsplit("/", 1)[-1].split(".")[0] != url.rsplit("/", 1)[-1].split(".")[0]:
            return None
    return doll["nameKo"], "character", _RANKS[doll["rarity"]], (), (url,)


def _role_card(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _one

    # 공식 명부의 ?role= 값은 표시 순번이다. 그림의 게임 ID와 같은 카드의 이름을 읽는다.
    url = f"{_ROLE}{item_id}.png"
    cards = _catalog(catalogs, _anchors, _OFFICIAL)
    card = _one([body for _, body in cards if f'src="{url}"' in body])
    title = _one(re.findall(r'<div class="allroles-roles-name-name-div[^"]*">([^<]+)', card))
    return unescape(title).strip(), url


def _official(item_id, catalogs):
    original = _exilium(item_id, catalogs, "doll")
    if original and original[1]:
        name, rank = original[1], original[0]["rarity"]
    else:
        doll = _doll(item_id, catalogs)
        if not doll:
            return None
        name, rank = doll["nameKo"], _RANKS[doll["rarity"]]
    title, url = _role_card(item_id, catalogs)
    if title != name:
        return None
    return name, "character", rank, (url,), ()


def _team(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _json, _one

    # 한국어 도감에 아직 없는 인형만 공식 명부의 이름·그림과 편성 도구의 등급으로 확인한다.
    original = _exilium(item_id, catalogs, "doll")
    if _exilium(item_id, catalogs, "weapon") or (original and original[1]):
        return None
    rows = _catalog(catalogs, _json, _TEAM)["dolls"]
    doll = _one([r for r in rows if str(r["gunDataId"]) == item_id])
    if doll["preview"] is not False or doll["rarity"] not in ("Elite", "Standard"):
        return None
    rank = _RANKS[doll["rarity"]]
    if original and str(original[0]["rarity"]) != str(rank):
        return None
    name, url = _role_card(item_id, catalogs)
    return name, "character", rank, (url,), ()


def _wiki_weapons(url):
    from src.core.gacha_catalog_sources import _page_data, _unique

    payload = _page_data(url)
    if payload.count('"rows":') != 1:
        raise ValueError("장비 목록을 식별할 수 없습니다.")
    data = payload.split('"rows":')[1].lstrip()
    return json.JSONDecoder(object_pairs_hook=_unique).raw_decode(data)[0]


def _wiki_weapon(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _one

    rows = _catalog(catalogs, _wiki_weapons, _WEAPONS)
    item = _one([r for r in rows if str(r["id"]) == item_id])
    if item.get("preview") or not item["icon"].startswith(_WIKI + "weapon/"):
        return None
    return None, "weapon", item["rank"], (item["icon"],), ()


def _room_weapon(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _json, _one

    rows = _catalog(catalogs, _json, _EQUIPMENT)["weapons"]
    item = _one([r for r in rows if str(r["gunWeaponDataId"]) == item_id])
    if item["preview"] is not False or item["regionTag"] not in ("en", "cn"):
        return None
    path = item["imageUrl"]
    if not re.fullmatch(r"/game-assets/weapons/[a-z0-9-]+\.webp", path):
        return None
    return None, "weapon", _RANKS[item["rarity"]], (_ROOM + "/web/public" + path,), ()


SOURCES = (_gf2kr, _portrait, _official, _team)
WEAPON_ICONS = (_wiki_weapon, _room_weapon)
