"""Encore에서 누락된 명조 공명자·무기를 공식 공략과 공개 도감으로 보완한다."""

import re

_KURO = "https://guide-server.aki-game.net/role/avatar/list"
_MATERIAL = "https://guide-res.aki-game.net/introduction/material/"
_TRACKER = "https://wuwatracker.com"
_CHARACTERS = f"{_TRACKER}/ko/characters"
_WEAPONS = f"{_TRACKER}/ko/weapons"
_PORTRAIT = "/api/character-portraits/file/"
_ICONS = {"character": "/api/character-icons/file/", "weapon": "/api/weapon-icons/file/"}
_WIKI = "https://wuthering.wiki"
IMAGE_PREFIXES = (
    _MATERIAL, f"{_WIKI}/img/weapon_",
    *(_TRACKER + path for path in (*_ICONS.values(), _PORTRAIT)),
)


def allows_metadata(url):
    return url in (_KURO, _CHARACTERS, _WEAPONS) or re.fullmatch(
        rf"{re.escape(_WIKI)}/weapon_[1-9][0-9]{{0,19}}\.html", url
    ) is not None


def _kuro(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _json, _one

    data = _catalog(catalogs, _json, _KURO)
    if data["code"] != 200:
        return None
    matches = [row for row in data["data"] if row["roleGbId"] == item_id]
    if not matches:
        return None
    row = _one(matches)
    name = _one([text["name"] for text in row["texts"] if text["language"] == "ko"])

    def material(field):
        url = row.get(field)
        return (url,) if isinstance(url, str) and url.startswith(_MATERIAL) else ()

    return name, "character", row["star"], material("cardPictureUrl"), material("illustrationPictureUrl")


def _tracker_list(url):
    from src.core.gacha_catalog_sources import _one, _tracker_rows

    # RSC 문서 번호와 사이트 내부 번호는 게임 품목 ID가 아니다.
    return _one([rows for rows in _tracker_rows(url) if isinstance(rows, list) and rows
                 and isinstance(rows[0], dict) and "gid" in rows[0]])


def _tracker(item_id, catalogs):
    from src.core.gacha_catalog_sources import _catalog, _one

    matches = []
    for kind, url in (("character", _CHARACTERS), ("weapon", _WEAPONS)):
        rows = _catalog(catalogs, _tracker_list, url)
        matches.extend((kind, row) for row in rows if str(row["gid"]) == item_id)
    if not matches:
        return None
    kind, row = _one(matches)

    def images(field, prefix):
        source = row.get(field)
        path = source.get("url") if isinstance(source, dict) else None
        return (_TRACKER + path,) if isinstance(path, str) and path.startswith(prefix) else ()

    heroes = images("portraitSrc", _PORTRAIT) if kind == "character" else ()
    return row["name"], kind, row["rarity"], images("iconSrc", _ICONS[kind]), heroes


def weapon_icon(item_id, catalogs):
    """한국어 도감에서 무기로 확인한 ID의 그림만 보완한다."""
    from src.core.gacha_catalog_sources import _get, _one

    html = _get(f"{_WIKI}/weapon_{item_id}.html").decode("utf-8-sig")
    title_id = _one(re.findall(r"<title>[^<]+ \(([0-9]+)\)</title>", html))
    path = _one(re.findall(r'<img\s+class="icon-weapon"\s+src="([^"]+)"', html))
    rank = _one(re.findall(r"Rarity:\s*([1-5])-star\b", html))
    if title_id != item_id or path != f"/img/weapon_{item_id}.png":
        return None
    return None, "weapon", rank, (_WIKI + path,), ()


SOURCES = (_kuro, _tracker)
WEAPON_ICONS = (weapon_icon,)
