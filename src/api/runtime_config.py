"""Shared runtime URL/port helpers and the single request path for the local API server."""

from __future__ import annotations

import os
from typing import Any

import requests


DEFAULT_API_PORT = 8000
LOCAL_API_HOST = "127.0.0.1"


def resolve_api_port(default: int = DEFAULT_API_PORT) -> int:
    """Return the configured API port, falling back to the stable default."""
    raw_port = os.environ.get("HH_API_PORT")
    if not raw_port:
        return default
    try:
        port = int(raw_port)
    except ValueError:
        return default
    return port if 0 < port < 65536 else default


def resolve_local_api_base_url(base_url: str | None = None) -> str:
    """Return the loopback URL GUI clients should use for the local API."""
    if base_url:
        return str(base_url).rstrip("/")
    return f"http://{LOCAL_API_HOST}:{resolve_api_port()}"


def local_api_request(method: str, url: str, **kwargs: Any) -> requests.Response:
    """호스트 앱이 로컬 API로 보내는 모든 HTTP 요청이 지나는 한 곳이다.

    시스템·환경 변수의 프록시 설정을 따르지 않고 직접 연결한다. 그래서 소녀전선2 캡처 프록시가
    켜져 있든, 닫히는 중이든, 닫힌 채 시스템 설정에 남아 있든 결과가 같다.
    요청마다 새 Session을 쓰고 닫는다. 스레드 사이에 공유하는 연결이 없고, 절전 복귀 뒤 풀에 남은
    소켓에 막히지 않는다. 나머지 인자와 반환값은 `requests.request`와 같다.
    """
    with requests.Session() as session:
        session.trust_env = False
        return session.request(method, url, **kwargs)


def dashboard_url(base_url: str | None = None) -> str:
    """Return the dashboard entry URL for a local API base URL."""
    return f"{resolve_local_api_base_url(base_url)}/dashboard"


def gui_health_url(base_url: str | None = None) -> str:
    """Return the GUI/backend readiness endpoint URL for a local API base URL."""
    return f"{resolve_local_api_base_url(base_url)}/api/gui/health"
