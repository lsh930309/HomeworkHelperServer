"""명조 공개 일정과 품목을 공식 공략 및 공개 도감으로 확인한다."""

import json
import re
from datetime import datetime

_EVENTS = "https://raw.githubusercontent.com/Sanma5657/wuwa-wiki-public/main/events.json"
_ENCORE = "https://api-v2.encore.moe/api/ko"
ENCORE_IMAGES = "https://api-v2.encore.moe/resource/Data/Game/"
_METRIC = "https://raw.githubusercontent.com/WuwaMetric/WuwaMetric-Data/main/ko-kr"
_METRIC_IMAGES = "https://api.encore.moe/resource/Data/Game/"
_KURO = "https://guide-server.aki-game.net/role/avatar/list"
_GUIDES = "https://guide-server.aki-game.net/introduction/list?roleGbId="
GUIDE_INFO = "https://guide-server.aki-game.net/introduction/info?roleGbId="
_MATERIAL = "https://guide-res.aki-game.net/introduction/material/"
_WIKI = "https://wuthering.wiki"
IMAGE_PREFIXES = (_MATERIAL, _METRIC_IMAGES, f"{_WIKI}/img/weapon_")
_ID = r"[1-9][0-9]{0,19}"


def allows_metadata(url):
    return url in (_EVENTS, _KURO) or any(re.fullmatch(pattern, url) for pattern in (
        rf"{re.escape(_ENCORE)}/(character|weapon)/{_ID}",
        rf"{re.escape(_METRIC)}/(character|weapon)/{_ID}\.json",
        rf"{re.escape(_GUIDES)}{_ID}",
        rf"{re.escape(GUIDE_INFO)}{_ID}&id={_ID}",
        rf"{re.escape(_WIKI)}/weapon_{_ID}\.html",
    ))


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


def _encore_item(item_id, template, images):
    """Encore와 한국어 미러의 같은 품목 형식을 검증하되 그림은 각 출처의 경로만 쓴다."""
    from src.core.gacha_catalog_sources import _get, _one, _unique

    matches = []
    for kind, key in (("character", "Id"), ("weapon", "ItemId")):
        raw = _get(template.format(kind=kind, item_id=item_id))
        if not raw:
            continue
        row = json.loads(raw, object_pairs_hook=_unique)
        if row is None or row == {}:
            continue
        if str(row[key]) != item_id or row.get("IsTrial", False):
            raise ValueError("공명자 또는 무기 ID가 일치하지 않습니다.")
        matches.append((kind, row))
    kind, row = _one(matches)
    if kind == "character":
        icons = _image(row.get("RoleHeadIconLarge"), images)
        heroes = _image(row.get("FormationRoleCard"), images)
        return row["Name"]["Content"], kind, row["QualityId"], icons, heroes
    icon = row.get("Icon")
    icons = ()
    if isinstance(icon, str):
        path, _, asset = icon.rpartition(".")
        if path.startswith("/Game/") and asset and asset == path.rsplit("/", 1)[-1]:
            icons = (images + path.removeprefix("/Game/") + ".webp",)
    return row["WeaponName"], kind, row["QualityId"], icons, ()


def _image(url, prefix):
    return (url,) if isinstance(url, str) and url.startswith(prefix) else ()


def encore(item_id, catalogs):
    return _encore_item(item_id, _ENCORE + "/{kind}/{item_id}", ENCORE_IMAGES)


def _metric(item_id, catalogs):
    return _encore_item(item_id, _METRIC + "/{kind}/{item_id}.json", _METRIC_IMAGES)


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

    return (name, "character", row["star"], _image(row.get("cardPictureUrl"), _MATERIAL),
            _image(row.get("illustrationPictureUrl"), _MATERIAL))


def kuro_weapon(item_id, catalogs):
    """첫 공명자의 한국어 공략 한 편만 보완 회차에서 공유한다."""
    from src.core.gacha_catalog_sources import _catalog, _json, _one

    roles = _catalog(catalogs, _json, _KURO)
    if roles["code"] != 200 or not roles["data"]:
        return None
    role = roles["data"][0]["roleGbId"]
    guides = _catalog(catalogs, _json, _GUIDES + role)
    if guides["code"] != 200:
        return None
    guide = next((
        row["id"] for row in guides["data"]
        if row["role"]["roleGbId"] == role and any(
            t["language"] == "ko" and (t.get("introductionName") or "").strip() for t in row["texts"]
        )
    ), None)
    if type(guide) is not int:
        return None
    response = _catalog(catalogs, _json, f"{GUIDE_INFO}{role}&id={guide}")
    data = response["data"]
    if response["code"] != 200 or data["id"] != guide or data["role"]["roleGbId"] != role:
        return None
    row = _one([r for r in data["weapon"]["items"] if str(r["gbId"]) == item_id])
    name = _one([t["name"] for t in row["texts"] if t["language"] == "ko"])
    return name, "weapon", row["star"], _image(row.get("pictureUrl"), _MATERIAL), ()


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


SOURCES = (_kuro, kuro_weapon, _metric)
WEAPON_ICONS = (weapon_icon,)
