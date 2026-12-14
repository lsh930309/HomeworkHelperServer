"""호스트에서 허용한 대상의 가챠 기록을 한 번 조회해 로컬 API에 전달한다."""
from __future__ import annotations

from collections.abc import Callable
import logging

from src.api.runtime_config import resolve_local_api_base_url


logger = logging.getLogger(__name__)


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
    *, process_id: str, game: str, server: str, uid: str, is_current: Callable[[], bool],
) -> None:
    """한 번 확정한 대상만 사용하고 폐기된 작업의 응답은 반영하지 않는다."""
    if game != "zzz" or not is_current():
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
