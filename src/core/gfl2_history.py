"""호스트 프록시가 게임 요청에서 얻은 주소·토큰으로 소녀전선2 한국판 발주 기록만 읽는다.

조회 형식은 Elmo(vitafinn/elmo-tracker-gfl2) request/FetchGachaRecordList.go를 따른다. 같은 URL(쿼리 포함)로
POST form(type_id, next)을 보내고 Authorization 원값을 붙인다. 응답은 {code, data:{list:[{pool_id,item,time}], next}}다.
토큰·주소는 반환값·로그·예외 메시지 어디에도 넣지 않는다.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import json
import re
import time
from urllib.parse import urlsplit


# 기록 조회 서버 허용 목록(한국판 HAOPLAY·다크윈터 KR). 프록시 캡처 범위도 이 집합을 쓴다.
RECORD_HOSTS = frozenset({
    "gf2-gacha-record-kr.haoplay.com",
    "gf2-gacha-record-kr.sunborngame.com",
})
_PATH = "/list"
# Elmo 저장소 POOL_SUPPORT.md의 풀 번호. 한국판에서 풀마다 실제 응답을 아직 실측하지 않았다.
_POOL_TYPES = (1, 2, 3, 4, 5, 6, 7, 9, 10)
_MAX_PAGES = 1000
# Elmo에는 없지만 공개 서버에 연속 요청을 몰아 보내지 않도록 요청 사이에 두는 간격(초).
_INTERVAL = 0.3
_MAX_BODY = 1024 * 1024
_MAX_CURSOR = 4096
_REQUIRED = ("item", "pool_id", "time")
# 공개 도구가 게임 클라이언트와 같게 보내는 헤더. 재시도는 하지 않고 실패하면 ValueError로 끝낸다.
_CLIENT_HEADERS = {
    "User-Agent": "UnityPlayer/2019.4.40f1 (UnityWebRequest/1.0, libcurl/7.80.0-DEV)",
    "X-Unity-Version": "2019.4.40f1",
    "Content-Type": "application/x-www-form-urlencoded",
}
# 프록시 캡처가 만드는 인증 쌍의 키. 값마다 검사 하나를 둔다. 키를 늘릴 때 여기에 추가한다.
_AUTH_KEYS = {
    "url": lambda value: len(value) <= 4096,
    "token": lambda value: re.fullmatch(r"[^\s\"\\]{1,4096}", value) is not None,
}


def normalize_host(host: str) -> str:
    """허용 목록 비교용 호스트 표기. 소문자로 바꾸고 끝의 점 하나를 지운다."""
    return host.lower().removesuffix(".")


def is_record_host(host: str) -> bool:
    return normalize_host(host) in RECORD_HOSTS


def _parse_auth(auth: str) -> dict[str, str]:
    """프록시 캡처가 만든 인증 쌍 문자열을 검증해 dict로 돌려준다. 어떤 실패도 내용을 드러내지 않는다."""
    try:
        value = json.loads(auth) if isinstance(auth, str) and len(auth) <= 16384 else None
    except ValueError:
        value = None
    if (not isinstance(value, dict) or value.keys() != _AUTH_KEYS.keys()
            or not all(isinstance(value[key], str) and check(value[key]) for key, check in _AUTH_KEYS.items())):
        raise ValueError
    try:
        parts = urlsplit(value["url"])
        port = parts.port
    except ValueError:
        raise ValueError from None
    # 쿼리(game_channel_id 등)는 서버가 요구하므로 허용하고 그대로 보낸다. userinfo·포트·프래그먼트는 금지한다.
    if (parts.scheme != "https" or parts.hostname is None or "@" in parts.netloc or port is not None
            or ":" in parts.netloc or not is_record_host(parts.hostname)
            or parts.path != _PATH or parts.fragment or "#" in value["url"]):
        raise ValueError
    return value


def _convert_time(value) -> str:
    # Elmo 명세에서 time은 유닉스 초(int)다. 그 밖의 형식은 받지 않는다.
    if type(value) is not int:
        raise ValueError
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        raise ValueError from None


def _read_body(response) -> bytes:
    body = bytearray()
    for chunk in response.iter_content(65536):
        body += chunk
        if len(body) > _MAX_BODY:
            raise ValueError
    return bytes(body)


def _request_page(session, url: str, token: str, pool: int, cursor: str | None) -> tuple[list, str]:
    import requests

    body = {"type_id": pool} if cursor is None else {"next": cursor, "type_id": pool}
    session.cookies.clear()
    try:
        with session.post(
            url, data=body, timeout=10, allow_redirects=False, stream=True,
            headers={**_CLIENT_HEADERS, "Authorization": token},
        ) as response:
            # 401·403(토큰 만료·거부)을 포함한 모든 비 200 응답은 실패다.
            if response.status_code != 200:
                raise ValueError
            result = json.loads(_read_body(response))
    except (requests.RequestException, ValueError):
        raise ValueError from None
    data = result.get("data") if isinstance(result, dict) else None
    if (type(result.get("code") if isinstance(result, dict) else None) is not int
            or result["code"] != 0 or not isinstance(data, dict)
            or not isinstance(data.get("list"), list) or not isinstance(data.get("next"), str)
            or len(data["next"]) > _MAX_CURSOR):
        raise ValueError
    return data["list"], data["next"]


def read_gfl2_history(auth: str, active: dict, is_current: Callable[[], bool]) -> dict:
    """_POOL_TYPES의 모든 풀을 끝까지 읽는다. 중간 실패는 모두 ValueError 하나로 끝내고 부분 결과를 돌려주지 않는다."""
    import requests

    fields = _parse_auth(auth)
    url, token = fields["url"], fields["token"]
    if active.get("game") != "gfl2":
        raise ValueError

    rows = []
    first = True
    with requests.Session() as session:
        session.trust_env = False
        for pool in _POOL_TYPES:
            cursor = None
            seen: set[str] = set()
            order = 0
            for _page in range(_MAX_PAGES):
                if not is_current():
                    raise ValueError
                if not first:
                    time.sleep(_INTERVAL)
                first = False
                records, cursor = _request_page(session, url, token, pool, cursor)
                for record in records:
                    if not isinstance(record, dict) or any(key not in record for key in _REQUIRED):
                        raise ValueError
                    item, pool_id = record["item"], record["pool_id"]
                    if type(item) not in (int, str) or type(pool_id) not in (int, str, type(None)):
                        raise ValueError
                    # 회차가 없는 발주는 pool_id가 0이나 빈 값으로 온다. 숫자 형식은 저장 단계가 검사한다.
                    pool_id = "" if pool_id is None else str(pool_id)
                    rows.append({
                        "poolType": pool, "poolId": pool_id if pool_id.strip("0") else None,
                        "itemId": str(item), "name": None, "rarity": None,
                        "time": _convert_time(record["time"]), "raw_order": order,
                    })
                    order += 1
                if cursor == "":
                    break
                if cursor in seen:
                    raise ValueError
                seen.add(cursor)
            else:
                raise ValueError
    return {"uid": active["uid"], "server": active["server"], "pulls": rows}
