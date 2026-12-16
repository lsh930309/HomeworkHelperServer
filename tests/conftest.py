"""외부 자원 관측 검사의 운영 데이터·인증·네트워크 접근을 한 곳에서 막는다."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import urllib.request
import webbrowser

import pytest


@pytest.fixture(autouse=True)
def block_wuwa_game_logs(monkeypatch):
    """모든 검사에서 실제 명조 로그 파일을 읽지 못하게 단일 읽기 입구를 막는다.

    로그 내용이 필요한 검사는 이 입구를 fake로 다시 주입한다.
    """
    from src.core import wuwa_log

    def blocked(*args, **kwargs):
        raise AssertionError("검사에서 실제 명조 로그 읽기를 차단했습니다")

    monkeypatch.setattr(wuwa_log, "_read_from", blocked)


@pytest.fixture(autouse=True)
def no_gfl2_client_table(monkeypatch):
    """설치된 소녀전선2의 Player.log와 품목 표를 읽지 않는다. 표가 필요한 검사는 폴더를 다시 주입한다."""
    from src.core import gfl2_table

    monkeypatch.setattr(gfl2_table, "_data_dir", lambda: None)
    monkeypatch.setattr(gfl2_table, "_cache", None)


@pytest.fixture
def resource_test_isolation(monkeypatch, tmp_path):
    """명시적으로 선택한 자원 검사 모듈만 사용하는 격리 경계다.

    앱 경로를 평가하는 모듈이 collection 때 import되므로 환경변수는 pytest를
    시작하기 전에 지정해야 한다. 함수 fixture에서 뒤늦게 지정하지 않는다.
    실제 제공자·설정·HTTP가 필요하면 각 검사에서 fake를 명시적으로 주입한다.
    """
    from src.data import database, crud
    from src.utils.hoyolab_config import HoYoLabConfig
    from src.utils.nikke_config import NikkeConfig
    from src.utils.browser_cookie_extractor import BrowserCookieExtractor
    from src.services.wuwa import WuwaGateway
    from src.utils.wuwa_config import WuwaConfig
    import aiohttp
    import requests

    app_data = os.environ.get("HH_TEST_APPDATA_DIR")
    assert app_data, "pytest 시작 전 HH_TEST_APPDATA_DIR 임시 경로를 지정해야 한다"
    isolated_root = Path(app_data).resolve()
    assert isolated_root != Path.home() / ".config" / "HomeworkHelper"
    assert Path(database.base_dir).resolve() == isolated_root
    assert Path(HoYoLabConfig.CONFIG_DIR).resolve() == isolated_root
    assert Path(NikkeConfig.CONFIG_DIR).resolve() == isolated_root

    def blocked(*args, **kwargs):
        raise AssertionError("격리 자원 검사에서 실제 인증·브라우저·네트워크 접근을 차단했습니다")

    # 모든 실제 인증 읽기·쓰기는 이 두 저장소 경계를 지나야 한다.
    for config, names in (
        (HoYoLabConfig, ("load_credentials", "save_credentials", "clear_credentials")),
        (NikkeConfig, ("load_session", "save_session", "clear_session")),
    ):
        for name in names:
            monkeypatch.setattr(config, name, blocked)
    # 브라우저 프로필 탐색과 로그인 창 열기는 모두 운영 사용자 상태에 닿는다.
    for name in ("extract_from_browser", "_get_cookie_db_path", "_get_firefox_profiles_dir",
                 "_get_local_state_path", "_get_encryption_key", "_decrypt_cookie_value"):
        monkeypatch.setattr(BrowserCookieExtractor, name, blocked)
    monkeypatch.setattr(webbrowser, "open", blocked)
    # 명조는 별도 token store 없이 런처 캐시를 읽는다. 새 단일 입구도 실조회 전에 막는다.
    monkeypatch.setattr(WuwaGateway, "read_accounts", blocked)
    monkeypatch.setattr(WuwaGateway, "post_json", blocked)
    for name in ("load_selected_resource_key", "save_account", "clear_account", "exists", "remove_created_account"):
        monkeypatch.setattr(WuwaConfig, name, blocked)

    monkeypatch.setattr(requests.sessions.Session, "request", blocked)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", blocked)
    monkeypatch.setattr(urllib.request, "urlopen", blocked)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", blocked)
    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    # Qt의 외부 URL 열기는 Python subprocess를 통하지 않을 수 있다.
    from PySide6.QtGui import QDesktopServices
    monkeypatch.setattr(QDesktopServices, "openUrl", blocked)
    # 선택된 HTTP 래퍼 밖으로 새 호출이 생겨도 외부 연결·DNS로 빠져나가지 못한다.
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)

    # 운영 engine/session은 fixture로 사용하지 않는다. 검사는 별도 in-memory DB를 주입한다.
    monkeypatch.setattr(database.engine, "connect", blocked)
    monkeypatch.setattr(database.gacha_engine, "connect", blocked)
    monkeypatch.setattr(crud, "base_dir", str(tmp_path / "mutation-backups"))


@pytest.fixture
def isolate_gacha_db(resource_test_isolation, monkeypatch):
    """각각의 합성 호스트와 나란히 전용 이력 파일을 둔다."""
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import NullPool
    from src.data import database

    engines = []

    def install(directory):
        path = directory / "gacha_history.db"
        engine = create_engine(f"sqlite:///{path}", poolclass=NullPool)
        event.listen(engine, "connect", database.set_sqlite_pragma)
        engines.append(engine)
        monkeypatch.setattr(database, "gacha_engine", engine)
        monkeypatch.setattr(database, "gacha_db_path", str(path))
        return {database.GachaBase: engine}

    yield install
    for engine in engines:
        engine.dispose()


@pytest.fixture
def wuwa_config_memory(resource_test_isolation, monkeypatch):
    """실제 설정 입구 차단 뒤에만 명조의 앱 소유 선택을 메모리로 주입한다."""
    from types import SimpleNamespace
    from src.utils.wuwa_config import WuwaConfig
    state = SimpleNamespace(selected="waveplate@Asia@799900001", exists=True, writes=[], fail_write=False)
    def save(_self, selected_resource_key):
        if state.fail_write:
            return False
        state.selected, state.exists = selected_resource_key, True
        state.writes.append(selected_resource_key)
        return True
    monkeypatch.setattr(WuwaConfig, "load_selected_resource_key", lambda self: state.selected)
    monkeypatch.setattr(WuwaConfig, "exists", lambda self: state.exists)
    monkeypatch.setattr(WuwaConfig, "save_account", save)
    monkeypatch.setattr(WuwaConfig, "clear_account", lambda self: save(self, None))
    def remove_created(_self):
        state.selected, state.exists = None, False
        return True
    monkeypatch.setattr(WuwaConfig, "remove_created_account", remove_created)
    return state
