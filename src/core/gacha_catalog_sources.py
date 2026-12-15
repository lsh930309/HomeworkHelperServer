"""계정 정보 없이 공개 한국어 도감에서 한 품목의 표시 자료를 가져온다."""

import json
import re

import requests

_ENCORE = "https://api-v2.encore.moe"
_STARWARD = "https://starward-static.scighost.com/metadata/v1/zzz/ZZZGachaInfo.nap_global.ko-kr.json"
_ENKA = "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/zzz"
_EXILIUM = "https://exilium.xyz/ko"
_METADATA = {_STARWARD, f"{_ENKA}/avatars.json", f"{_ENKA}/weapons.json",
             f"{_EXILIUM}/doll", f"{_EXILIUM}/weapon"}
_IMAGES = {
    "wuwa": (f"{_ENCORE}/resource/Data/Game/",) * 2,
    "zzz": ("https://act-webstatic.hoyoverse.com/", "https://enka.network/ui/zzz/"),
    "gfl2": ("https://cdn.exilium.xyz/",) * 2,
}


def _get(url: str, *, image: bool = False) -> bytes:
    """404는 빈 자료로 처리하고 일시적인 HTTP 실패는 호출자에게 전달한다."""
    if image:
        if (not any(url.startswith(prefixes) for prefixes in _IMAGES.values())
                or not re.fullmatch(r"https://[a-z0-9.-]+/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.(png|webp)", url)):
            raise ValueError("허용하지 않는 도감 이미지 경로입니다.")
    elif url not in _METADATA and not re.fullmatch(
        r"https://api-v2\.encore\.moe/api/ko/(character|weapon)/[1-9][0-9]{0,19}", url
    ):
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


def _wuwa(item_id):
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
        return (row["Name"]["Content"], kind, row["QualityId"], row["RoleHeadIconLarge"],
                row.get("FormationRoleCard"))
    path, _, asset = row["Icon"].rpartition(".")
    if not path.startswith("/Game/") or asset != path.rsplit("/", 1)[-1]:
        raise ValueError("무기 아이콘 경로를 확인할 수 없습니다.")
    return row["WeaponName"], kind, row["QualityId"], f"{_ENCORE}/resource/Data{path}.webp", None


def _catalog(catalogs, load, key):
    # 자동 보완 한 회차에서만 공용 목록을 공유한다. 미응답 원천에도 연속 요청하지 않는다.
    if key not in catalogs:
        catalogs[key] = None
        catalogs[key] = load(key)
    if catalogs[key] is None:
        raise ValueError("도감 목록을 확인할 수 없습니다.")
    return catalogs[key]


def _zzz(item_id, catalogs):
    response = _catalog(catalogs, _json, _STARWARD)
    data = response["data"]
    if response["retcode"] != 0 or data["game"] != "nap" or data["lang"] != "ko-kr":
        raise ValueError("젠레스 존 제로 한국어 도감이 아닙니다.")
    row = _one([entry for entry in data["list"] if str(entry["id"]) == item_id])
    matches = []
    for kind, collection in (("character", "avatars"), ("weapon", "weapons")):
        catalog = _catalog(catalogs, _json, f"{_ENKA}/{collection}.json")
        if item_id in catalog:
            matches.append((kind, catalog[item_id]))
    kind, entry = _one(matches)
    if entry["Rarity"] != row["rarity"]:
        raise ValueError("두 도감의 품목 등급이 일치하지 않습니다.")
    hero = entry.get("Image") if kind == "character" else None
    return row["name"], kind, row["rarity"], row["icon"], f"https://enka.network{hero}" if hero else None


def _exilium_data(collection):
    html = _get(f"{_EXILIUM}/{collection}").decode("utf-8-sig")
    decode = json.JSONDecoder(object_pairs_hook=_unique).raw_decode
    chunks = (decode(html, m.end())[0] for m in re.finditer(r"self\.__next_f\.push\(", html))
    payload = "".join(c[1] for c in chunks if len(c) == 2 and c[0] == 1 and isinstance(c[1], str))

    def field(name):
        marker = f'"{name}":'
        if payload.count(marker) != 1:
            raise ValueError("소녀전선2 도감 항목을 식별할 수 없습니다.")
        return decode(payload, payload.index(marker) + len(marker))[0]

    return field(f"{collection}sData"), field("messages")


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
        return name, "character", row["rarity"], row["avatar_rate_up"], row.get("avatar_half")
    return name, "weapon", row["rarity"], "https://cdn.exilium.xyz/" + row["image"], None


def fetch_catalog_item(game: str, item_id: str, *, catalogs=None, require_hero=False) -> dict:
    """품목을 확정할 수 없으면 ValueError, 통신 실패 시 RequestException을 올린다."""
    if not isinstance(item_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", item_id):
        raise ValueError("잘못된 품목 ID입니다.")
    try:
        if game == "wuwa":
            name, kind, rank, icon, hero = _wuwa(item_id)
        else:
            lookup = {"zzz": _zzz, "gfl2": _gfl2}[game]
            name, kind, rank, icon, hero = lookup(item_id, {} if catalogs is None else catalogs)
        if require_hero and not hero:
            raise ValueError("도감의 큰 그림이 아직 제공되지 않았습니다.")
        if not isinstance(name, str) or not name.strip() or str(rank) not in ("1", "2", "3", "4", "5"):
            raise ValueError("품목 이름이나 등급을 확인할 수 없습니다.")
        icon_prefix, hero_prefix = _IMAGES[game]
        if not icon.startswith(icon_prefix) or (hero and not hero.startswith(hero_prefix)):
            raise ValueError("도감과 그림의 출처가 일치하지 않습니다.")
        icon_data = _get(icon, image=True)
        hero_data = _get(hero, image=True) if hero else None
        if not icon_data or hero_data == b"":
            raise ValueError("도감 그림이 비어 있습니다.")
        return {
            "name": name.strip(), "kind": kind, "rank": str(rank), "icon": icon_data,
            "hero": hero_data,
        }
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError) as error:
        raise ValueError("지원하지 않는 게임 또는 도감 형식입니다.") from error
