"""소녀전선2 도감 그림. 이름·종류·등급은 설치된 클라이언트 표나 기존 도감이 정하고, 공개 출처는 그림만 준다."""

import re
from html import unescape

from src.core import gfl2_table


_OFFICIAL = "https://gf2.haoplay.com/kr/roleinfo/allroles.html"
# 상세 페이지는 ?role= 값과 관계없이 모든 인형의 슬라이드를 담는다.
_DETAIL = "https://gf2.haoplay.com/kr/roleinfo/"
_ROLES = "https://res.17996cdn.net/gf2/kr/images/home/roles/"
_CARD = _ROLES + "allroles-roles-"
_FULL = _ROLES + "roles-img-"
_WIKI = "https://planner.gfl.tsuncloud.com/v1/gfl2-global/icons/"
_HALF = _WIKI + "portrait/Avatar_Half_"
_WEAPON = _WIKI + "weapon/"
IMAGE_PREFIXES = (_CARD, _FULL, _HALF, _WEAPON)
_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError)


def client_item(item_id, catalogs):
    """설치된 한국판 클라이언트 표의 (이름, 종류, 등급, 아이콘 키). 한 보완 회차에서 표를 한 번만 확인한다."""
    if "gfl2-client" not in catalogs:
        catalogs["gfl2-client"] = gfl2_table.read_items()
    return (catalogs["gfl2-client"] or {}).get(item_id)


def allows_metadata(url):
    return url in (_OFFICIAL, _DETAIL)


def _anchors(url):
    from src.core.gacha_catalog_sources import _get

    return re.findall(r'<a\b([^>]*)>(.*?)</a>', _get(url).decode("utf-8-sig"), re.DOTALL)


def _slides(url):
    from src.core.gacha_catalog_sources import _get

    html = _get(url).decode("utf-8-sig")
    slides = []
    for slide in re.split(r'<div class="swiper-slide swiper-slide[0-9]+">', html)[1:]:
        names = re.findall(r'<div class="role-name">([^<]+)</div>', slide)
        images = re.findall(rf'src="({re.escape(_FULL)}[A-Za-z0-9_-]+_pc\.png)(?:\?v=[0-9]+)?"', slide)
        slides.append(([unescape(n).strip() for n in names], images))
    return slides


def _official_hero(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _one

    # 명부 카드의 그림 주소가 게임 ID다. 같은 카드의 한국어 이름으로 상세 페이지의 전신 그림을 찾는다.
    cards = _catalog(catalogs, _anchors, _OFFICIAL)
    card = _one([body for _, body in cards if f'src="{_CARD}{item_id}.png"' in body])
    title = unescape(_one(re.findall(r'<div class="allroles-roles-name-name-div[^"]*">([^<]+)', card))).strip()
    slides = _catalog(catalogs, _slides, _DETAIL)
    _, images = _one([slide for slide in slides if slide[0] == [title]])
    return _one(images)


def _heroes(item_id, catalogs, half):
    try:
        official = [_official_hero(item_id, catalogs)]
    except _ERRORS:
        official = []
    yield from official
    yield from half


def images(item_id, kind, key, catalogs):
    """(아이콘 후보, 큰 그림 후보) 주소. 공식 전신 그림 주소는 큰 그림을 받을 때 처음 계산한다."""
    if kind == "weapon":
        return ([f"{_WEAPON}{key}_256.png"] if key and key.startswith("Weapon_") else []), []
    code = key[len("Item_Icon_Gun_"):] if key and key.startswith("Item_Icon_Gun_") else ""
    half = [f"{_HALF}{code}.png"] if code else []
    return [f"{_CARD}{item_id}.png", *half], _heroes(item_id, catalogs, half)
