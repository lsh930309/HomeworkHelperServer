"""소녀전선2 도감 그림. 이름·종류·등급은 설치된 클라이언트 표나 기존 도감이 정한다."""

import re
from html import unescape

from src.core import gfl2_table


_OFFICIAL = "https://gf2.haoplay.com/kr/roleinfo/allroles.html"
# 상세 페이지는 ?role= 값과 관계없이 모든 인형의 슬라이드를 담는다.
_DETAIL = "https://gf2.haoplay.com/kr/roleinfo/"
_CDN = "https://res.17996cdn.net/gf2/"
_ROLES = _CDN + "kr/images/home/roles/"
_CARD = _ROLES + "allroles-roles-"
# 공식 한국어 상세의 전신 보기 버튼은 일부 인형에 공용 대만판 그림을 연결한다.
_FULL = (_ROLES + "ilus-", _CDN + "kr/images/juese/ilus-", _CDN + "tw/images/home/ilus-")
_PC = re.compile(re.escape(_ROLES) + r"(?:roles-img-)?((?!(?:head|ilus)[_-])[A-Za-z0-9]+)(?:[_-]pc|_[0-9a-f]{10})\.png")
_WIKI = "https://planner.gfl.tsuncloud.com/v1/gfl2-global/icons/"
_HEAD = _WIKI + "avatar/Avatar_Head_"
_WEAPON = _WIKI + "weapon/"
IMAGE_PREFIXES = (_ROLES, *_FULL, _HEAD, _WEAPON)
_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError)


def client_item(item_id, catalogs):
    """설치된 한국판 클라이언트 표의 (이름, 종류, 등급, 아이콘 키). 한 보완 회차에서 표를 한 번만 확인한다."""
    if "gfl2-client" not in catalogs:
        catalogs["gfl2-client"] = gfl2_table.read_items()
    items = catalogs["gfl2-client"] or {}
    row = items.get(item_id)
    if row and row[1] == "weapon":
        if "gfl2-keys" not in catalogs:
            catalogs["gfl2-keys"] = gfl2_table.unique_weapon_keys(items)
        if item_id not in catalogs["gfl2-keys"]:
            return (*row[:3], None)
    return row


def prepare_weapon_images(missing, catalogs, stopped):
    """도감에 없는 장비를 한 설치본의 표와 묶음에서 회차당 한 번 찾는다."""
    from src.core import gfl2_weapon_bundle

    data = gfl2_table._data_dir()
    if data is None:
        return
    catalogs["gfl2-client"] = gfl2_table.read_items(data)
    keys = set()
    for item_id, ranks in missing.items():
        row = client_item(item_id, catalogs)
        if row and row[1] == "weapon" and row[3] and (ranks == {None} or row[2] in ranks):
            keys.add(row[3])
    if not keys or stopped():
        return
    try:
        directory = data / "LocalCache" / "Data" / "AssetBundles_Windows"
        catalogs["gfl2-weapons"] = gfl2_weapon_bundle.read_weapon_images(directory, keys, stopped=stopped)
    except Exception:
        # 설치 리소스가 없거나 판독을 지원하지 않으면 기존 공개 도감에서 보완한다.
        return


def allows_metadata(url):
    return url in (_OFFICIAL, _DETAIL)


def allows_image(url):
    # 구형 PC 그림은 별도 접두사가 없어 디렉터리와 파일명 규격까지 확인한다.
    for prefix in _FULL:
        if url.startswith(prefix):
            return bool(re.fullmatch(r"[A-Za-z0-9]+(?:_[0-9a-f]{10})?\.(png|webp)", url.removeprefix(prefix)))
    if url.startswith(_ROLES):
        return bool(_PC.fullmatch(url) or re.fullmatch(
            r"(?:allroles-roles-[1-9][0-9]*|head-[A-Za-z0-9]+)\.png", url.removeprefix(_ROLES)))
    if url.startswith(_HEAD):
        return bool(re.fullmatch(r"[A-Za-z0-9_]+\.png", url.removeprefix(_HEAD)))
    return (url.startswith(_WEAPON) and url.endswith("_256.png")
            and gfl2_table.valid_icon_key(url.removeprefix(_WEAPON).removesuffix("_256.png"), "weapon"))


def _anchors(url):
    from src.core.gacha_catalog_sources import _get

    return re.findall(r'<a\b([^>]*)>(.*?)</a>', _get(url).decode("utf-8-sig"), re.DOTALL)


def _slides(url):
    from src.core.gacha_catalog_sources import _get

    html = _get(url).decode("utf-8-sig")
    slides = []
    for slide in re.split(r'<div class="swiper-slide swiper-slide[0-9]+">', html)[1:]:
        names = re.findall(r'<div class="role-name">([^<]+)</div>', slide)
        slides.append(([unescape(n).strip() for n in names], slide))
    return slides


def _official_images(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _one

    # 명부 카드의 그림 주소가 게임 ID다. 같은 카드의 한국어 이름으로 상세 페이지의 전신 그림을 찾는다.
    cards = _catalog(catalogs, _anchors, _OFFICIAL)
    card = _one([body for _, body in cards if f' src="{_CARD}{item_id}.png"' in body])
    title = unescape(_one(re.findall(r'<div class="allroles-roles-name-name-div[^"]*">([^<]+)', card))).strip()
    slides = _catalog(catalogs, _slides, _DETAIL)
    slide = _one([body for names, body in slides if names == [title]])
    # 구형의 PC/모바일 파일은 해시만 달라서 파일명만으로 구분할 수 없다.
    pc = []
    for tag in re.findall(r"<img\b[^>]*>", slide):
        if 'uk-hidden@m' in tag or not re.search(r'\sclass="[^"]*\b(?:uk-visible@m|ppcc)\b[^"]*"', tag):
            continue
        src = re.search(r'\ssrc="([^"?]+)(?:\?v=[0-9]+)?"', tag)
        if src and (match := _PC.fullmatch(src[1])):
            pc.append(match)
    large = re.findall(r'<div class="header-div full-img" data-src="([^"?]+)(?:\?v=?[0-9]+)?"', slide)
    heroes = [src for src in large if src.startswith(_FULL) and allows_image(src)]
    if len(heroes) != 1:
        heroes = []
    faces = []
    if pc:
        desktop = _one(pc)
        heroes = [url for url in heroes if re.search(rf'ilus-{re.escape(desktop[1])}[_.]', url, re.IGNORECASE)]
        heroes.insert(0, desktop[0])
        # 일부 슬라이드는 다른 인형의 얼굴을 가리킨다. PC 그림과 같은 이름만 쓴다.
        face = rf'<div class="head-img"><img src="({re.escape(_ROLES)}head-{re.escape(desktop[1])}\.png)"'
        faces = re.findall(face, slide, re.IGNORECASE)
    return faces, heroes


def images(item_id, kind, key, catalogs):
    """얼굴 초상화와 공식 일러스트를 나누고, 장비는 단일 원본을 공용으로 쓴다."""
    if kind == "weapon":
        return ([f"{_WEAPON}{key}_256.png"] if gfl2_table.valid_icon_key(key, kind) else []), []
    code = key[len("Item_Icon_Gun_"):] if key and key.startswith("Item_Icon_Gun_") else ""
    try:
        faces, heroes = _official_images(item_id, catalogs)
    except _ERRORS:
        faces, heroes = [], []
    avatars = [f"{_HEAD}{code}.png"] if code else []
    return [*avatars, *faces, f"{_CARD}{item_id}.png"], heroes
