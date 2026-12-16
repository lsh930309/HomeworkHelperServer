"""호스트에서 허용한 대상의 가챠 기록을 한 번 조회해 로컬 API에 전달한다."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import logging

from src.api.runtime_config import resolve_local_api_base_url
from src.core.gacha_history import GFL2_PULL_FIELDS
from src.core.wuwa_log import WuwaLogTail, find_log_files


logger = logging.getLogger(__name__)
Gfl2HistoryReader = Callable[[dict, Callable[[], bool]], dict | None]


def request_history(path: str, payload: dict | None = None) -> dict:
    """가챠 자료는 프록시·리디렉션 없이 호스트의 루프백 주소에서만 교환한다."""
    import requests

    with requests.Session() as session:
        session.trust_env = False
        url = resolve_local_api_base_url() + path
        if payload is None:
            response = session.get(url, timeout=5, allow_redirects=False)
        else:
            response = session.post(url, json=payload, timeout=30, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError
        return result


def collect_gacha_history(
    *, game: str, server: str, uid: str, is_current: Callable[[], bool], process_id: str | None = None,
    log_tail: WuwaLogTail | None = None, game_paths: Mapping[str, tuple[str | None, ...]] | None = None,
    read_gfl2_history: Gfl2HistoryReader | None = None,
) -> None:
    """한 번 확정한 대상만 사용하고 폐기된 작업의 응답은 반영하지 않는다.

    젠존제는 `process_id`로 저장한다. 명조와 소전2는 등록 중인 단일 실행을 확인한다.
    소전2는 제공자가 돌려준 계정과 발주 결과만 받는다.
    """
    if not is_current():
        return
    if game == "gfl2":
        if read_gfl2_history is not None and game_paths:
            _collect_gfl2(server, uid, is_current, game_paths, read_gfl2_history)
        return
    if game == "wuwa":
        if log_tail is not None and game_paths:
            _collect_wuwa(server, uid, is_current, log_tail, game_paths)
        return
    if game != "zzz":
        return
    try:
        from src.services.hoyolab import get_hoyolab_service

        data = get_hoyolab_service().get_zzz_gacha_history(
            server=server, uid=uid, is_current=is_current,
        )
        if not is_current():
            return
        if data is None:
            logger.warning("젠존제 연동 계정과 가챠 기록을 확인하지 못했습니다.")
            return
        if not data["list"]:
            return
        request_history("/api/gacha-history/collect", {
            "process_id": process_id, "game": game, "server": server, "uid": uid,
            "session_id": None, "runtime_token": None, "data": data,
        })
    except Exception:
        # 작업 큐의 오류 메시지로 계정·응답·SDK 예외가 전파되지 않게 한다.
        logger.warning("가챠 기록 갱신에 실패했습니다. 다음 주기에 다시 확인합니다.")


def _collect_gfl2(
    server: str, uid: str, is_current: Callable[[], bool],
    game_paths: Mapping[str, tuple[str | None, ...]], read_gfl2_history: Gfl2HistoryReader,
) -> None:
    """완료된 소전2 결과만 같은 계정과 게임 실행에 반영한다."""
    try:
        path = "/api/gacha-history/active/gfl2"
        active = request_history(path)
        if (active.get("process_id") not in game_paths
                or (active.get("game"), active.get("server"), active.get("uid")) != ("gfl2", server, uid)
                or not is_current()):
            return

        def current() -> bool:
            return is_current() and request_history(path) == active

        data = read_gfl2_history(active.copy(), current)
        if not data or (data.get("server"), data.get("uid")) != (server, uid):
            return
        # 결과 외의 필드는 루프백 요청에도 포함시키지 않는다.
        if data.keys() != {"server", "uid", "pulls"}:
            raise ValueError
        pulls = data["pulls"]
        if not isinstance(pulls, list) or any(
            not isinstance(row, dict) or not row.keys() <= GFL2_PULL_FIELDS
            or any(value is not None and type(value) not in (str, int) for value in row.values())
            for row in pulls
        ):
            raise ValueError
        if pulls and current():
            request_history("/api/gacha-history/collect", {**active, "data": data})
    except Exception:
        logger.warning("소녀전선2 발주 기록을 반영하지 못했습니다.")


def _collect_wuwa(
    server: str, uid: str, is_current: Callable[[], bool],
    log_tail: WuwaLogTail, game_paths: Mapping[str, tuple[str | None, ...]],
) -> None:
    """이번 실행의 로그에 새로 기록된 링크가 있을 때만 조회한다. 링크는 메모리에서만 쓴다."""
    try:
        from src.core.wuwa_history import _same_process, read_wuwa_history

        path = "/api/gacha-history/active/wuwa"
        active = request_history(path)
        # 실행 중인 프로세스가 일정에 묶인 명조 등록 중 하나일 때만 그 프로세스의 경로로 로그를 찾는다.
        paths = game_paths.get(active.get("process_id")) if active else None
        if (paths is None or (active.get("server"), active.get("uid")) != (server, uid)
                or not _same_process(active["runtime_token"])):
            return

        def current() -> bool:
            return is_current() and request_history(path) == active and _same_process(active["runtime_token"])

        files = next((found for found in map(find_log_files, paths) if found), ())
        link = log_tail.latest(files, active["runtime_token"])
        if link is None:
            return
        data = read_wuwa_history(link, active, current)
        if not current() or not data["pulls"]:
            return
        request_history("/api/gacha-history/collect", {**active, "data": data})
    except Exception:
        # 링크·계정·응답·예외 내용을 남기지 않는다. 다음에 기록 화면을 열면 다시 조회한다.
        logger.warning("명조 가챠 기록 갱신에 실패했습니다. 게임에서 기록 화면을 다시 열면 재시도합니다.")
