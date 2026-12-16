"""계정 정보 없이 공개 도감과 픽업 일정을 읽는다."""

import json
import re

import requests
from PIL import Image

from src.core import gacha_gfl2_sources, gacha_wuwa_sources
from src.core.gacha_catalog import _check_image

_ENKA = "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/zzz"
_HOYO_ICON = "https://act-webstatic.hoyoverse.com/game_record/zzzv2/role_square_avatar/role_square_avatar_"
_ENKA_IMAGE = "https://enka.network/ui/zzz/"
_NANOKA = "https://static.nanoka.cc/assets/zzz/"
_ZZZ_CALENDAR = "https://api.ennead.cc/mihoyo/zenless/calendar?lang=ko-kr"
_RNGMOE_CONFIG = "https://zzz.rng.moe/api/v1/gacha/config?game=zzz"
_METADATA = {f"{_ENKA}/locs.json", f"{_ENKA}/avatars.json", f"{_ENKA}/weapons.json",
             _ZZZ_CALENDAR, _RNGMOE_CONFIG}
_IMAGES = {
    "wuwa": (gacha_wuwa_sources.ENCORE_IMAGES,),
    "zzz": (_HOYO_ICON, _ENKA_IMAGE, _NANOKA),
}
_EXTRA = {"wuwa": gacha_wuwa_sources, "gfl2": gacha_gfl2_sources}
_PROVIDERS = {
    "api-v2.encore.moe": "encore", "api.encore.moe": "encore",
    "guide-res.aki-game.net": "kuro", "wuthering.wiki": "wuthering-wiki",
    "act-webstatic.hoyoverse.com": "hoyoverse", "enka.network": "enka",
    "static.nanoka.cc": "nanoka", "res.17996cdn.net": "haoplay",
    "planner.gfl.tsuncloud.com": "tsuncloud",
}


def _get(url: str, *, image: bool = False) -> bytes:
    """404는 빈 자료로 처리하고 일시적인 HTTP 실패는 호출자에게 전달한다."""
    if image:
        if (not (any(url.startswith(prefixes) for prefixes in _IMAGES.values())
                 or url.startswith(gacha_wuwa_sources.IMAGE_PREFIXES)
                 or gacha_gfl2_sources.allows_image(url))
                or not re.fullmatch(r"https://[a-z0-9.-]+/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.(png|webp)", url)):
            raise ValueError("허용하지 않는 도감 이미지 경로입니다.")
    elif url not in _METADATA and not any(module.allows_metadata(url) for module in _EXTRA.values()):
        raise ValueError("허용하지 않는 도감 주소입니다.")

    limit = (8 if image else 2) * 1024 * 1024
    with requests.Session() as session:
        session.trust_env = False
        # 공식 공략 상세는 언어를 생략하면 본문이 비어 있다.
        options = {"headers": {"x-language": "ko"}} if url.startswith(gacha_wuwa_sources.GUIDE_INFO) else {}
        with session.get(url, allow_redirects=False, timeout=(3, 6), stream=True, **options) as response:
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


def rngmoe_config() -> dict:
    """젠존제 전체 복원 파일을 대조할 때만 공개 배너 설정을 읽는다."""
    return _json(_RNGMOE_CONFIG)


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
        source = gacha_wuwa_sources.banner_windows if game == "wuwa" else _zzz_windows
        for pool, start, end, items in source():
            if (type(start) is not int or type(end) is not int or not 0 < start < end
                    or not items or any(type(i) is not int or i <= 0 for i in items)):
                raise ValueError("배너 기간이나 픽업 대상이 올바르지 않습니다.")
            windows.append({"type": pool, "start": start, "end": end, "items": sorted({str(i) for i in items})})
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError) as error:
        raise ValueError("공개 배너 형식을 확인할 수 없습니다.") from error
    return windows


def _first_image(urls, prefixes, artwork, purpose):
    for url in urls:
        if not isinstance(url, str) or not url.startswith(prefixes):
            continue
        try:
            raw = _get(url, image=True)
            _check_image(raw)
        except (OSError, ValueError, SyntaxError, RuntimeError, Image.DecompressionBombError):
            continue
        variant = "hero" if purpose == "ld" else "icon"
        artwork[variant] = {"provider": _PROVIDERS[url.split("/")[2]], "purpose": purpose}
        return raw
    return None


def _gfl2(item_id, catalogs, existing):
    # 이름·종류·등급은 기존 도감이나 설치된 클라이언트 표만 정한다. 둘 다 없으면 등록을 보류한다.
    client = gacha_gfl2_sources.client_item(item_id, catalogs)
    identity = (existing["name"], existing["kind"], existing["rank"]) if existing else client and client[:3]
    if not identity:
        raise ValueError("소녀전선2 품목의 이름과 등급을 확인할 수 없습니다.")
    if client and identity != client[:3]:
        raise ValueError("소녀전선2 품목이 클라이언트 표와 일치하지 않습니다.")
    name, kind, rank = identity
    if not existing and kind == "weapon":
        raw = catalogs.get("gfl2-weapons", {}).get(client[3])
        if raw is not None:
            try:
                _check_image(raw, client_weapon=True)
            except (OSError, ValueError, SyntaxError, RuntimeError, Image.DecompressionBombError):
                pass
            else:
                return {"name": name, "kind": kind, "rank": rank, "icon": raw, "hero": None,
                        "artwork": {"icon": {"provider": "gfl2-client", "purpose": "weapon"}}}
    icons, heroes = gacha_gfl2_sources.images(item_id, kind, client and client[3], catalogs)
    prefixes = gacha_gfl2_sources.IMAGE_PREFIXES
    # 아이콘을 등록한 품목은 큰 그림만 조회한다.
    artwork = {}
    icon = None if existing else _first_image(icons, prefixes, artwork, "portrait" if kind == "character" else "weapon")
    hero = _first_image(heroes, prefixes, artwork, "ld") if kind == "character" else None
    if not (hero if existing else icon):
        raise ValueError("필요한 공개 도감 자료를 확보하지 못했습니다.")
    return {"name": name, "kind": kind, "rank": rank, "icon": icon, "hero": hero, "artwork": artwork}


def fetch_catalog_item(game: str, item_id: str, *, catalogs=None, existing=None, portrait=None) -> dict:
    """공개 도감을 순서대로 읽어 같은 품목의 누락된 그림만 보완한다."""
    if not isinstance(item_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", item_id):
        raise ValueError("잘못된 품목 ID입니다.")
    if catalogs is None:
        catalogs = {}
    if game == "gfl2":
        return _gfl2(item_id, catalogs, existing)
    primary = {"wuwa": gacha_wuwa_sources.encore, "zzz": _zzz}
    if game not in primary:
        raise ValueError("지원하지 않는 게임입니다.")
    sources = [(primary[game], _IMAGES[game], False)]
    if game in _EXTRA:
        module = _EXTRA[game]
        sources.extend((lookup, module.IMAGE_PREFIXES, False) for lookup in module.SOURCES)
        sources.extend((lookup, module.IMAGE_PREFIXES, True) for lookup in module.WEAPON_ICONS)
    identity = (existing["name"], existing["kind"], existing["rank"]) if existing else None
    icon, hero = portrait, None
    artwork = {"icon": {"provider": "bundled", "purpose": "portrait"}} if portrait else {}
    for lookup, prefixes, weapon_icon in sources:
        # 무기 그림 전용 자료는 이름과 분류·등급을 먼저 확인한 경우에만 조회한다.
        if weapon_icon:
            if not identity or identity[1] != "weapon":
                continue
        elif lookup is gacha_wuwa_sources.kuro_weapon and identity and identity[1] != "weapon":
            continue  # 공명자의 큰 그림을 보완할 때에는 무기 공략을 조회하지 않는다.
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
            icon = _first_image(icons, prefixes, artwork, "portrait" if kind == "character" else "weapon")
        if kind == "character" and hero is None:
            hero = _first_image(heroes, prefixes, artwork, "ld")
        if (icon or existing) and (hero or kind == "weapon"):
            break
    if not (hero if existing else icon):
        raise ValueError("필요한 공개 도감 자료를 확보하지 못했습니다.")
    name, kind, rank = identity
    return {"name": name, "kind": kind, "rank": rank, "icon": icon, "hero": hero, "artwork": artwork}
