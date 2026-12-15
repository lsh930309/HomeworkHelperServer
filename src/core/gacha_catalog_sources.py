"""계정 정보 없이 공개 도감과 픽업 일정을 읽는다."""

import json
import re
from datetime import datetime, timedelta, timezone

import requests
from PIL import Image

from src.core import gacha_gfl2_sources, gacha_wuwa_sources
from src.core.gacha_catalog import _check_image

_ENCORE = "https://api-v2.encore.moe"
_ENKA = "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/zzz"
_HOYO_ICON = "https://act-webstatic.hoyoverse.com/game_record/zzzv2/role_square_avatar/role_square_avatar_"
_ENKA_IMAGE = "https://enka.network/ui/zzz/"
_NANOKA = "https://static.nanoka.cc/assets/zzz/"
_EXILIUM = "https://exilium.xyz/ko"
_WUWA_TIMELINE = "https://wuwatracker.com/timeline"
_WUWA_CHARACTERS = "https://wuwatracker.com/characters"
_ZZZ_CALENDAR = "https://api.ennead.cc/mihoyo/zenless/calendar?lang=ko-kr"
_METADATA = {f"{_ENKA}/locs.json", f"{_ENKA}/avatars.json", f"{_ENKA}/weapons.json",
             f"{_EXILIUM}/doll", f"{_EXILIUM}/weapon", _WUWA_TIMELINE, _WUWA_CHARACTERS, _ZZZ_CALENDAR}
_IMAGES = {
    "wuwa": (f"{_ENCORE}/resource/Data/Game/",),
    "zzz": (_HOYO_ICON, _ENKA_IMAGE, _NANOKA),
    "gfl2": ("https://cdn.exilium.xyz/",),
}
_EXTRA = {"wuwa": gacha_wuwa_sources, "gfl2": gacha_gfl2_sources}


def _get(url: str, *, image: bool = False) -> bytes:
    """404는 빈 자료로 처리하고 일시적인 HTTP 실패는 호출자에게 전달한다."""
    if image:
        if (not (any(url.startswith(prefixes) for prefixes in _IMAGES.values())
                 or any(url.startswith(module.IMAGE_PREFIXES) for module in _EXTRA.values()))
                or not re.fullmatch(r"https://[a-z0-9.-]+/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.(png|webp)", url)):
            raise ValueError("허용하지 않는 도감 이미지 경로입니다.")
    elif url not in _METADATA and not re.fullmatch(
        r"https://api-v2\.encore\.moe/api/ko/(character|weapon)/[1-9][0-9]{0,19}", url
    ) and not any(module.allows_metadata(url) for module in _EXTRA.values()):
        raise ValueError("허용하지 않는 도감 주소입니다.")

    limit = (8 if image else 2) * 1024 * 1024
    with requests.Session() as session:
        session.trust_env = False
        with session.get(url, allow_redirects=False, timeout=(3, 6), stream=True) as response:
            if response.status_code == 404 and not image:
                return b""
            if response.status_code != 200:
                raise requests.HTTPError(f"도감 HTTP {response.status_code}")
            if int(response.headers.get("Content-Length", "0")) > limit:
                raise ValueError("도감 자료가 너무 큽니다.")
            body = bytearray()
            for chunk in response.iter_content(64 * 1024):
                if len(body) + len(chunk) > limit:
                    raise ValueError("도감 자료가 너무 큽니다.")
                body.extend(chunk)
            return bytes(body)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("도감 필드가 중복되었습니다.")
    return result


def _one(matches):
    if len(matches) != 1:
        raise ValueError("품목을 한 종류로 식별할 수 없습니다.")
    return matches[0]


def _json(url):
    return json.loads(_get(url).decode("utf-8-sig"), object_pairs_hook=_unique)


def _wuwa(item_id, catalogs):
    matches = []
    for kind, key in (("character", "Id"), ("weapon", "ItemId")):
        raw = _get(f"{_ENCORE}/api/ko/{kind}/{item_id}")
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
        icon = row.get("RoleHeadIconLarge")
        return (row["Name"]["Content"], kind, row["QualityId"], (icon,) if icon else (),
                (row.get("FormationRoleCard"),))
    icon = row.get("Icon")
    icons = ()
    if isinstance(icon, str):
        path, _, asset = icon.rpartition(".")
        if path.startswith("/Game/") and asset and asset == path.rsplit("/", 1)[-1]:
            icons = (f"{_ENCORE}/resource/Data{path}.webp",)
    return row["WeaponName"], kind, row["QualityId"], icons, ()


def _catalog(catalogs, load, key):
    # 자동 보완 한 회차에서만 공용 목록을 공유한다. 미응답 원천에도 연속 요청하지 않는다.
    if key not in catalogs:
        catalogs[key] = None
        catalogs[key] = load(key)
    if catalogs[key] is None:
        raise ValueError("도감 목록을 확인할 수 없습니다.")
    return catalogs[key]


def _zzz(item_id, catalogs):
    matches = []
    for kind, collection in (("character", "avatars"), ("weapon", "weapons")):
        catalog = _catalog(catalogs, _json, f"{_ENKA}/{collection}.json")
        if item_id in catalog:
            matches.append((kind, catalog[item_id]))
    kind, entry = _one(matches)
    rank = entry["Rarity"]
    if rank not in ((3, 4) if kind == "character" else (2, 3, 4)):
        raise ValueError("젠레스 존 제로 품목 등급이 올바르지 않습니다.")
    key = entry["Name" if kind == "character" else "ItemName"]
    name = _catalog(catalogs, _json, f"{_ENKA}/locs.json")["ko"][key]
    if name == key:
        raise ValueError("도감 이름이 아직 제공되지 않았습니다.")
    if kind == "weapon":
        if not re.fullmatch(r"/ui/zzz/Weapon_[a-zA-Z0-9_]+\.png", entry["ImagePath"]):
            raise ValueError("W-엔진 아이콘 경로를 확인할 수 없습니다.")
        return name, kind, rank, ("https://enka.network" + entry["ImagePath"],), ()

    # 공식 초상화는 게임 ID를, 두 도감의 기본 일러스트는 별도의 그림 번호를 쓴다.
    icons = (f"{_HOYO_ICON}{item_id}.png",)
    circle = entry.get("CircleIcon")
    if circle and re.fullmatch(r"/ui/zzz/IconRoleCircle[0-9]+\.png", circle):
        icons += ("https://enka.network" + circle,)
    heroes = ()
    image = re.fullmatch(r"/ui/zzz/(IconRole[0-9]+)\.png", entry.get("Image") or "")
    if image:
        base = image[1]
        heroes = (f"{_ENKA_IMAGE}{base}.png", f"{_NANOKA}{base}.webp")
    return name, kind, rank, icons, heroes


def _page_data(url):
    html = _get(url).decode("utf-8-sig")
    decode = json.JSONDecoder(object_pairs_hook=_unique).raw_decode
    chunks = (decode(html, m.end())[0] for m in re.finditer(r"self\.__next_f\.push\(", html))
    return "".join(c[1] for c in chunks if len(c) == 2 and c[0] == 1 and isinstance(c[1], str))


def _exilium_data(collection):
    payload = _page_data(f"{_EXILIUM}/{collection}")
    decode = json.JSONDecoder(object_pairs_hook=_unique).raw_decode

    def field(name):
        marker = f'"{name}":'
        if payload.count(marker) != 1:
            raise ValueError("소녀전선2 도감 항목을 식별할 수 없습니다.")
        return decode(payload, payload.index(marker) + len(marker))[0]

    return field(f"{collection}sData"), field("messages")


def _tracker_rows(url):
    # RSC 문서 번호는 페이지를 다시 빌드할 때 달라진다.
    payload = _page_data(url)
    decode = json.JSONDecoder(object_pairs_hook=_unique).raw_decode
    for match in re.finditer(r"(?m)^[0-9a-f]+:(?=[\[{])", payload):
        yield decode(payload, match.end())[0]


def _wuwa_time(value):
    # Tracker의 아시아 시각 후보만 반환한다. 서버별 적용 범위는 이력 대조에서 정한다.
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}(?::[0-9]{2})?", value):
        raise ValueError("명조 배너 시각을 확인할 수 없습니다.")
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone(timedelta(hours=8))).timestamp())


def _wuwa_windows():
    banners = _one([r["banners"] for r in _tracker_rows(_WUWA_TIMELINE)
                    if isinstance(r, dict) and isinstance(r.get("banners"), list)])
    characters = _one([r for r in _tracker_rows(_WUWA_CHARACTERS)
                       if isinstance(r, list) and r and isinstance(r[0], dict) and "gid" in r[0]])
    for row in banners:
        if row["banner"]["isBannerEvent"] is not True:
            continue
        # Tracker group은 동시 배너의 표시 위치다. 게임 배너 번호로 변환하지 않는다.
        name = row["name"].rpartition(" - ")[2]
        if name.endswith(" Weapon Banner"):
            continue
        item = _one([c["gid"] for c in characters if c["rarity"] == 5 and name == c["name"] + " Banner"])
        yield "1", _wuwa_time(row["startDate"]), _wuwa_time(row["endDate"]), [item]


def _zzz_windows():
    channels = {"GACHA_TYPE_CHARACTER_UP": ("2", "agents"), "GACHA_TYPE_WEAPON_UP": ("3", "w_engines")}
    for row in _json(_ZZZ_CALENDAR)["banners"]:
        channel = channels.get(row["banner_type"])
        if channel:
            pool, field = channel
            items = [item["id"] for item in row[field] if item["rarity"] == "S"]
            yield pool, row["start_time"], row["end_time"], items


def fetch_banner_windows(game: str) -> list[dict]:
    """개별 공개 배너의 시작·종료 초와 최고 등급 후보를 보존한다."""
    if game not in ("wuwa", "zzz"):
        return []
    windows = []
    try:
        for pool, start, end, items in (_wuwa_windows() if game == "wuwa" else _zzz_windows()):
            if (type(start) is not int or type(end) is not int or not 0 < start < end
                    or not items or any(type(i) is not int or i <= 0 for i in items)):
                raise ValueError("배너 기간이나 픽업 대상이 올바르지 않습니다.")
            windows.append({"type": pool, "start": start, "end": end, "items": sorted({str(i) for i in items})})
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError) as error:
        raise ValueError("공개 배너 형식을 확인할 수 없습니다.") from error
    return windows


def _gfl2(item_id, catalogs):
    matches = []
    for collection in ("doll", "weapon"):
        rows, messages = _catalog(catalogs, _exilium_data, collection)
        for row in rows:
            if str(row["id"]) == item_id:
                key = f"{collection.upper()}_{item_id}"
                if messages[key] == key:
                    raise ValueError("도감 이름이 아직 제공되지 않았습니다.")
                matches.append((collection, row, messages[key]))
    collection, row, name = _one(matches)
    if collection == "doll":
        return name, "character", row["rarity"], (row.get("avatar_rate_up"),), (row.get("avatar_half"),)
    image = row.get("image")
    return name, "weapon", row["rarity"], (f"https://cdn.exilium.xyz/{image}",) if image else (), ()


def _first_image(urls, prefixes):
    for url in urls:
        if not isinstance(url, str) or not url.startswith(prefixes):
            continue
        try:
            raw = _get(url, image=True)
            _check_image(raw)
        except (OSError, ValueError, SyntaxError, RuntimeError, Image.DecompressionBombError):
            continue
        return raw
    return None


def fetch_catalog_item(game: str, item_id: str, *, catalogs=None, existing=None) -> dict:
    """공개 도감을 순서대로 읽어 같은 품목의 누락된 그림만 보완한다."""
    if not isinstance(item_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", item_id):
        raise ValueError("잘못된 품목 ID입니다.")
    primary = {"wuwa": _wuwa, "zzz": _zzz, "gfl2": _gfl2}
    if game not in primary:
        raise ValueError("지원하지 않는 게임입니다.")
    sources = [(primary[game], _IMAGES[game], False)]
    if game in _EXTRA:
        module = _EXTRA[game]
        sources.extend((lookup, module.IMAGE_PREFIXES, False) for lookup in module.SOURCES)
        sources.extend((lookup, module.IMAGE_PREFIXES, True) for lookup in module.WEAPON_ICONS)
    if catalogs is None:
        catalogs = {}
    identity = (existing["name"], existing["kind"], existing["rank"]) if existing else None
    icon = hero = None
    for lookup, prefixes, weapon_icon in sources:
        # 무기 그림 전용 자료는 이름과 분류·등급을 먼저 확인한 경우에만 조회한다.
        if weapon_icon:
            if not identity or identity[1] != "weapon":
                continue
        elif game == "gfl2" and identity and identity[1] == "weapon":
            continue  # 소녀전선2의 나머지 보조 도감은 인형만 제공한다.
        try:
            candidate = lookup(item_id, catalogs)
            if candidate is None:
                continue
            name, kind, rank, icons, heroes = candidate
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
            continue
        if kind not in ("character", "weapon") or str(rank) not in ("1", "2", "3", "4", "5"):
            continue
        if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 128):
            continue
        # 한국어 이름이 없는 그림 전용 출처도 기존 도감의 분류·등급과 맞아야 한다.
        if identity is None:
            if name is None:
                continue
            identity = name.strip(), kind, str(rank)
        elif identity[1:] != (kind, str(rank)) or (name is not None and identity[0] != name.strip()):
            continue
        # 아이콘을 등록한 품목은 큰 그림만 조회한다.
        if icon is None and not existing:
            icon = _first_image(icons, prefixes)
        if kind == "character" and hero is None:
            hero = _first_image(heroes, prefixes)
        if (icon or existing) and (hero or kind == "weapon"):
            break
    if not (hero if existing else icon):
        raise ValueError("필요한 공개 도감 자료를 확보하지 못했습니다.")
    name, kind, rank = identity
    return {"name": name, "kind": kind, "rank": rank, "icon": icon, "hero": hero}
