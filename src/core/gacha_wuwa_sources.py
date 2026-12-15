"""명조 공개 일정과 품목을 공식 공략 및 공개 도감으로 확인한다."""

import re
from datetime import datetime

_EVENTS = "https://raw.githubusercontent.com/Sanma5657/wuwa-wiki-public/main/events.json"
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
    return url in (_EVENTS, _KURO, _CHARACTERS, _WEAPONS) or re.fullmatch(
        rf"{re.escape(_WIKI)}/weapon_[1-9][0-9]{{0,19}}\.html", url
    ) is not None


def _asia_second(value):
    # 파일의 종료 시각 .999는 현재 저장 형식에서 해당 초 전체를 포함한다.
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{3})?\+08:00", value):
        raise ValueError("명조 아시아 배너 시각을 확인할 수 없습니다.")
    return int(datetime.fromisoformat(value).timestamp())


def banner_windows():
    """동시 개최된 한정 공명자 배너마다 공식 도감으로 확인한 5성 한 명만 반환한다."""
    from src.core.gacha_catalog_sources import _json, _one

    calendar = _json(_EVENTS)
    servers = calendar["servers"]
    asia = _one([index for index, server in enumerate(servers) if server["id"] == 1])
    if (type(servers[asia]["id"]) is not int or servers[asia]["label"] != "CN/Asia/HMT/SEA"
            or servers[asia]["utc"] != "+8"):
        raise ValueError("명조 아시아 일정의 서버를 확인할 수 없습니다.")
    group = _one([row for row in calendar["list"] if type(row["id"]) is int and row["id"] == 1])
    catalog = _json(_KURO)
    if catalog["code"] != 200:
        raise ValueError("명조 공식 공명자 목록을 확인할 수 없습니다.")
    ranks = {row["roleGbId"]: row["star"] for row in catalog["data"]}
    if len(ranks) != len(catalog["data"]):
        raise ValueError("공식 도감의 공명자 ID가 중복되었습니다.")
    seen = set()
    for banner in group["child"]:
        # 선택형 하위 회차(1000961 등)도 type=1이다. 확인된 일반 모집의 100xxx 형식만 쓴다.
        event = banner["id"]
        if (type(banner["type"]) is not int or banner["type"] != 1
                or type(event) is not int or not 100001 <= event <= 100999):
            continue
        if event in seen:
            raise ValueError("명조 한정 공명자 배너 번호가 중복되었습니다.")
        seen.add(event)
        start, end = banner["time"][asia]
        ids = [drop["id"] for drop in banner["drops"]]
        if len(set(ids)) != len(ids) or any(
            type(i) is not int or i <= 0 or type(ranks.get(str(i))) is not int or ranks[str(i)] not in (4, 5)
            for i in ids
        ):
            raise ValueError("명조 픽업 공명자의 등급을 확인할 수 없습니다.")
        item = _one([i for i in ids if ranks[str(i)] == 5])
        yield "1", _asia_second(start), _asia_second(end), [item]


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
