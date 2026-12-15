"""본인이 직접 전달한 명조 글로벌 PC 열람 링크에서 해당 실행의 기록만 읽는다."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from itertools import groupby, pairwise
import re

import psutil


_PAGE = "https://aki-gm-resources-oversea.aki-game.net/aki/gacha/index.html#/record?"
_QUERY = "https://gmserver-api.aki-game2.net/gacha/record/query"
# 서버 코드는 사용자 UID와 무관하다. 게임이 UTC+8로 표시하는 지역만 지원한다.
_SERVERS = {
    "asia": "86d52186155b148b5c138ceb41be9650",
    "hmt": "919752ae5ea09c1ced910dd668a63ffb",
    "sea": "10cd7254d57e58ae560b15d51e34b4c8",
}
# 실측에서 유형 10~12에도 기록이 있었고, 공개 트래커들도 1~13을 조회한다. 빈 유형은 빈 목록이다.
_POOL_TYPES = range(1, 14)


def _same_process(runtime_token: str) -> bool:
    """감시 주기 사이 종료되었거나 PID가 재사용된 실행을 제외한다."""
    try:
        _, pid, started = runtime_token.rsplit(":", 2)
        process = psutil.Process(int(pid))
        return process.is_running() and abs(process.create_time() - float(started)) <= 0.001
    except (ValueError, OSError, psutil.Error):
        return False


def _request_pool(session, payload: dict) -> list[dict]:
    session.cookies.clear()
    response = session.post(_QUERY, json=payload, timeout=10, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError
    result = response.json()
    if (not isinstance(result, dict) or type(result.get("code")) is not int
            or result["code"] != 0 or not isinstance(result.get("data"), list)):
        raise ValueError
    return result["data"]


def _assign_pull_order(rows: list[dict]) -> None:
    """배너별 획득행을 백업과 같은 최신순으로 맞추고 묶음 안의 획득 순번을 붙인다."""
    # 시각이 모두 같으면 최신순으로 본다. 양방향이 섞인 응답은 순번을 추정하지 않는다.
    if any(a["time"] < b["time"] for a, b in pairwise(rows)):
        if any(a["time"] > b["time"] for a, b in pairwise(rows)):
            return
        rows.reverse()

    for _, group in groupby(rows, key=lambda row: row["time"]):
        batch = list(group)
        if len(batch) in (1, 10):
            for position, row in enumerate(reversed(batch), 1):
                row.update(group=position, isSorted=True)


def read_wuwa_history(link: str, active: dict, is_current: Callable[[], bool]) -> dict:
    """링크 자체는 전송하지 않는다. 조회에 필요한 값은 이번 작업에서만 사용한다."""
    import requests

    # 입력 주소를 열지 않는다. 글로벌 PC 기록 화면의 단일 형식만 받는다.
    if len(link) > 4096 or not link.startswith(_PAGE):
        raise ValueError
    fields = {}
    for pair in link[len(_PAGE):].split("&"):
        key, _, value = pair.partition("=")
        if key in fields or not re.fullmatch(r"[a-zA-Z0-9._~-]+", value):
            raise ValueError
        fields[key] = value
    required = {"player_id", "svr_id", "record_id", "resources_id", "svr_area", "platform"}
    if (not required <= fields.keys() <= required | {"lang", "gacha_id", "gacha_type"}
            or fields["platform"] != "PC" or fields["svr_area"] != "global"
            or active["game"] != "wuwa" or fields["player_id"] != active["uid"]
            or fields["svr_id"] != _SERVERS.get(active["server"])):
        raise ValueError

    rows = []
    with requests.Session() as session:
        session.trust_env = False
        for pool in _POOL_TYPES:
            if not is_current():
                raise ValueError
            records = _request_pool(session, {
                "playerId": active["uid"], "serverId": fields["svr_id"],
                "cardPoolId": fields["resources_id"], "cardPoolType": pool,
                "recordId": fields["record_id"], "languageCode": "ko",
            })
            pool_rows = []
            for record in records:
                if (not isinstance(record, dict)
                        or str(record.get("playerId", active["uid"])) != active["uid"]
                        or record.get("serverId", fields["svr_id"]) != fields["svr_id"]):
                    raise ValueError
                # 게임 응답의 cardPoolType은 번역된 이름이다. 요청한 배너 번호로 대조한다.
                stamp = datetime.strptime(record["time"], "%Y-%m-%d %H:%M:%S")
                pool_rows.append({
                    "cardPoolType": pool, "resourceId": record["resourceId"],
                    "qualityLevel": record["qualityLevel"], "name": record["name"],
                    "time": stamp.isoformat() + "+08:00", "count": record.get("count"),
                })
            _assign_pull_order(pool_rows)
            rows.extend(pool_rows)
    return {"playerId": active["uid"], "server": active["server"], "pulls": rows}
