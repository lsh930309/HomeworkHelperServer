"""이전 실행이 남긴 소녀전선2 캡처 프록시가 다음 실행의 시작을 막지 않는다는 계약을 검증한다.

사고 흐름: 캡처 프록시를 켠 채 앱이 강제 종료·크래시로 끝나면 시스템 프록시가 닫힌 포트를 가리킨 채
남는다. 다음 실행이 로컬 API 준비 확인을 그 프록시로 보내면 응답을 받지 못해 시작을 포기하고, 프록시를
되돌리는 복구에도 도달하지 못한다. 그래서 주 인스턴스는 로컬 API를 처음 부르기 전에 복구하고, 복구가
실패해 프록시가 남더라도 로컬 API 요청은 그 프록시를 따르지 않는다.

`homework_helper.pyw`의 import·상수·함수 정의와 주 실행 블록을 실제 코드 그대로 실행한다. OS 경계만
바꾼다.
- 레지스트리·인증서: `gfl2_winsys.WindowsBackend` 한 곳을 `test_gfl2_winsys.FakeBackend`로 대체한다.
- 앱 데이터 폴더(복원 저널 위치): 검사별 임시 폴더.
- 로컬 API: `requests` 전송 어댑터 한 곳. 가짜 레지스트리의 시스템 프록시가 닫힌 포트이고 요청이 그
  프록시를 따르면 ProxyError, 서버가 없으면 ConnectionError, 그 밖에는 정상 응답을 돌려준다.
- 프로세스: 단일 인스턴스 판정, API 서버 자식 프로세스, Qt 창을 띄우는 `start_main_application`.

실제 레지스트리·시스템 프록시·네트워크·API 서버·Qt 창에는 닿지 않는다. 실제 Windows에서 강제 종료한 뒤의
재시작은 이 검사의 범위 밖이다.
"""
from __future__ import annotations

import ast
import json
import multiprocessing
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
import requests.adapters
import requests.utils

from src.core import gfl2_runtime as gfl2_runtime_module
from src.core import gfl2_winsys
from src.core.gfl2_runtime import Gfl2Runtime
from src.core.gfl2_winsys import PROXY_ENABLE, PROXY_SERVER, REG_DWORD, REG_SZ
from src.utils import app_paths
from test_gfl2_runtime import FakeCapture
from test_gfl2_winsys import FakeBackend


ENTRY = Path("homework_helper.pyw")
CAPTURE_PORT = 51515  # test_gfl2_runtime.FakeCapture가 돌려주는 포트
CAPTURE_PROXY = f"http://127.0.0.1:{CAPTURE_PORT}"
OURS = {PROXY_SERVER: (f"127.0.0.1:{CAPTURE_PORT}", REG_SZ), PROXY_ENABLE: (1, REG_DWORD)}
LOCAL_API = "http://127.0.0.1:8000"


def _entry_code():
    """진입 스크립트에서 부수효과 없는 정의(import·상수·함수·클래스)와 주 실행 블록을 나눠 컴파일한다.

    DPI 환경 변수 설정, Windows 전용 블록, IPC 명령 전용 분기는 실행하지 않는다.
    """
    tree = ast.parse(ENTRY.read_text(encoding="utf-8"))
    definitions, main_block = [], None
    for node in tree.body:
        if isinstance(node, ast.If):
            if isinstance(node.test, ast.Compare) and ast.unparse(node.test) == "__name__ == '__main__'":
                main_block = node
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef)):
            definitions.append(node)
        elif isinstance(node, ast.Assign) and all(isinstance(target, ast.Name) for target in node.targets):
            calls = [item for item in ast.walk(node.value) if isinstance(item, ast.Call)]
            if all(isinstance(call.func, ast.Name) and call.func.id == "frozenset" for call in calls):
                definitions.append(node)
    assert main_block is not None
    return (compile(ast.Module(definitions, type_ignores=[]), str(ENTRY), "exec"),
            compile(ast.Module(main_block.body, type_ignores=[]), str(ENTRY), "exec"))


DEFINITIONS, MAIN_BLOCK = _entry_code()


class _NoSleep:
    """준비 확인의 대기만 없앤다. 나머지 시간 함수는 그대로다."""

    def __getattr__(self, name: str):
        return getattr(time, name)

    @staticmethod
    def sleep(_seconds: float) -> None:
        return None


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """가짜 레지스트리와 앱 데이터 폴더, 로컬 API 서버 한 대를 가진 호스트."""
    backend = FakeBackend()
    app_data = tmp_path / "appdata"
    app_data.mkdir()
    state = SimpleNamespace(
        backend=backend, app_data=app_data, journal=app_data / "gfl2" / "proxy-journal.json",
        server_up=False, closed_proxies=set(), requests=[], calls=[], dialogs=[], gui_arguments=(),
    )

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "HH_API_PORT"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setattr(gfl2_winsys, "WindowsBackend", lambda: backend)
    # 진입 스크립트가 만드는 런타임도 실제 캡처 프록시(인증서 파일, 수신 포트)를 만들지 않는다.
    monkeypatch.setattr(gfl2_runtime_module, "Gfl2Capture", lambda _directory: FakeCapture())
    for module in (app_paths, gfl2_runtime_module):
        monkeypatch.setattr(module, "get_app_data_dir", lambda *_args, **_kwargs: str(app_data))

    def system_proxy() -> str | None:
        enable, server = backend.registry.get(PROXY_ENABLE), backend.registry.get(PROXY_SERVER)
        if not enable or enable[0] != 1 or not server:
            return None
        return server[0] if "://" in server[0] else "http://" + server[0]

    def system_proxies() -> dict[str, str]:
        address = system_proxy()
        return {} if address is None else {"http": address, "https": address, "ftp": address}

    def send(_adapter, request, **kwargs):
        proxy = requests.utils.select_proxy(request.url, kwargs.get("proxies"))
        assert request.url.startswith(LOCAL_API + "/"), "로컬 API가 아닌 주소로 요청했다"
        state.requests.append(SimpleNamespace(
            path=request.url[len(LOCAL_API):], proxy=proxy,
            system_proxy_closed=system_proxy() in state.closed_proxies,
        ))
        if proxy in state.closed_proxies:
            raise requests.exceptions.ProxyError("닫힌 프록시로 보낸 요청")
        if not state.server_up:
            raise requests.exceptions.ConnectionError("로컬 API 서버가 없다")
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"ok": True, "db_ready": True}).encode()
        response.headers["Content-Type"] = "application/json"
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(requests.utils, "getproxies", system_proxies)
    monkeypatch.setattr(requests.utils, "proxy_bypass", lambda _host: False)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)

    def spawn(**_kwargs):
        def start():
            state.calls.append("spawn_api_server")
            state.server_up = True
        return SimpleNamespace(pid=4321, start=start)

    monkeypatch.setattr(multiprocessing, "Process", spawn)
    monkeypatch.setattr(multiprocessing, "Event", object)
    from src.gui import runtime_logging
    monkeypatch.setattr(runtime_logging, "configure_gui_logging", lambda *_args, **_kwargs: tmp_path / "gui.log")

    def running_instance() -> Gfl2Runtime:
        """캡처를 켠 실행 하나. 실제 ProxySession이 저널을 쓰고 가짜 레지스트리를 캡처 포트로 돌린다."""
        runtime = Gfl2Runtime(app_data, capture_factory=lambda _directory: FakeCapture())
        runtime.sync(running=True)
        assert backend.registry[PROXY_SERVER] == OURS[PROXY_SERVER] and state.journal.exists()
        return runtime

    def crash_with_capture_on() -> None:
        """캡처를 켠 채 프로세스가 죽은 뒤의 상태. 저널과 프록시 값은 남고 lock과 포트는 OS가 거둔다."""
        notified_before = len(backend.notifications)
        crashed = running_instance()
        crashed._proxy._release()
        state.closed_proxies.add(CAPTURE_PROXY)
        del backend.notifications[notified_before:]  # 이전 실행의 알림은 이번 실행의 판정에서 뺀다.

    def launch(*, primary: bool = True) -> int | None:
        """주 실행 블록을 한 번 실행한다. 반환값은 `sys.exit` 코드(끝까지 가면 None)."""
        namespace = {"__name__": "homework_helper_entry_under_test"}
        exec(DEFINITIONS, namespace)

        def single_instance(application_name, main_app_start_callback):
            if primary:
                main_app_start_callback(SimpleNamespace(cleanup=lambda: None))
            else:
                state.calls.append("signal_existing_instance")

        def main_application(*args, **_kwargs):
            state.gui_arguments = args[1:]
            state.calls.append("start_main_application")

        def terminate_existing(**_kwargs):
            state.calls.append("terminate_existing_api_server")
            state.server_up = False
            return True

        namespace.update(
            WINDOWS_SECURITY_AVAILABLE=False,
            check_admin_requirement=lambda: None,
            _wants_server_only_mode=lambda *_args: False,
            cleanup_old_mei_folders=lambda: None,
            run_with_single_instance_check=single_instance,
            is_server_running=lambda: state.server_up,
            _is_existing_api_server_reusable=lambda: True,
            _terminate_existing_api_server=terminate_existing,
            _read_server_metadata_file=lambda: None,
            stop_api_server=lambda *_args, **_kwargs: state.calls.append("stop_api_server") or True,
            run_server_main=object(),
            get_app_data_dir=lambda *_args, **_kwargs: str(app_data),
            time=_NoSleep(),
            QApplication=SimpleNamespace(instance=lambda: None),
            QMessageBox=SimpleNamespace(critical=lambda *args: state.dialogs.append(args[-1])),
            start_main_application=main_application,
        )
        try:
            exec(MAIN_BLOCK, namespace)
        except SystemExit as stop:
            return stop.code
        return None

    state.running_instance = running_instance
    state.crash_with_capture_on = crash_with_capture_on
    state.launch = launch
    return state


def requests_sent_while_system_proxy_was_closed(machine) -> list[str]:
    return [item.path for item in machine.requests if item.system_proxy_closed]


def requests_sent_through_a_proxy(machine) -> list[str]:
    return [item.path for item in machine.requests if item.proxy is not None]


# --- 이전 실행이 캡처를 켠 채 죽은 뒤의 시작 ---------------------------------------------------


@pytest.mark.parametrize("original", [
    {},
    {PROXY_SERVER: ("corp.fixture:3128", REG_SZ), PROXY_ENABLE: (0, REG_DWORD)},
], ids=["no_user_proxy", "user_proxy_disabled"])
def test_start_after_crash_restores_proxy_before_first_local_request(machine, original):
    machine.backend.registry.update(original)
    machine.crash_with_capture_on()
    assert machine.backend.registry == OURS

    exit_code = machine.launch()

    assert machine.requests, "로컬 API를 한 번도 부르지 않았다"
    assert requests_sent_while_system_proxy_was_closed(machine) == []
    assert machine.backend.registry == original
    assert not machine.journal.exists()
    assert exit_code is None
    assert machine.calls == ["spawn_api_server", "start_main_application"]
    assert machine.dialogs == []


def test_start_after_crash_reuses_api_server_that_is_still_alive(machine):
    machine.crash_with_capture_on()
    machine.server_up = True  # 이전 실행의 API 서버는 살아 있다.

    exit_code = machine.launch()

    assert machine.requests and requests_sent_while_system_proxy_was_closed(machine) == []
    assert machine.backend.registry == {}
    assert not machine.journal.exists()
    assert exit_code is None
    # 살아 있는 서버를 죽은 것으로 보고 종료시키거나 새로 띄우지 않는다.
    assert machine.calls == ["start_main_application"]


def test_runtime_handed_to_the_gui_can_capture_again_after_recovery(machine):
    """복구를 마친 런타임이 GUI로 넘어가고, 이후 heartbeat가 캡처를 켜도 원래 값 기록이 온전하다."""
    original = {PROXY_SERVER: ("corp.fixture:3128", REG_SZ), PROXY_ENABLE: (0, REG_DWORD)}
    machine.backend.registry.update(original)
    machine.crash_with_capture_on()

    machine.launch()

    assert [type(argument) for argument in machine.gui_arguments] == [Gfl2Runtime]
    runtime = machine.gui_arguments[0]
    runtime.sync(running=True)
    assert machine.backend.registry == OURS and machine.journal.exists()
    runtime.shutdown()
    assert machine.backend.registry == original
    assert not machine.journal.exists()


# --- 반대 조건: 되돌릴 것이 없거나 되돌리면 안 되는 시작 ---------------------------------------


@pytest.mark.parametrize("registry", [
    {},
    {PROXY_SERVER: ("corp.fixture:3128", REG_SZ), PROXY_ENABLE: (0, REG_DWORD)},
], ids=["no_user_proxy", "user_proxy_disabled"])
def test_clean_start_does_not_touch_system_proxy(machine, registry):
    machine.backend.registry.update(registry)

    exit_code = machine.launch()

    assert machine.backend.registry == registry
    assert machine.backend.notifications == []
    assert not machine.journal.exists()
    assert exit_code is None
    assert machine.calls == ["spawn_api_server", "start_main_application"]
    assert requests_sent_while_system_proxy_was_closed(machine) == []


def test_proxy_changed_by_another_program_is_kept_and_only_journal_is_cleared(machine):
    machine.crash_with_capture_on()
    foreign = {PROXY_SERVER: ("other.fixture:9000", REG_SZ), PROXY_ENABLE: (1, REG_DWORD)}
    machine.backend.registry.update(foreign)

    exit_code = machine.launch()

    assert machine.backend.registry == foreign
    assert machine.backend.notifications == []
    assert not machine.journal.exists()
    assert exit_code is None and "start_main_application" in machine.calls
    # 남의 프록시가 켜져 있어도 로컬 API 요청은 그쪽으로 가지 않는다.
    assert machine.requests and requests_sent_through_a_proxy(machine) == []


def test_second_instance_leaves_first_instance_proxy_alone(machine):
    original = {PROXY_SERVER: ("corp.fixture:3128", REG_SZ), PROXY_ENABLE: (0, REG_DWORD)}
    machine.backend.registry.update(original)
    first = machine.running_instance()  # 첫 인스턴스가 캡처를 정상 사용 중이다.
    machine.server_up = True
    journal_before = machine.journal.read_text(encoding="utf-8")
    notifications_before = list(machine.backend.notifications)

    exit_code = machine.launch(primary=False)

    assert machine.backend.registry == OURS
    assert machine.journal.read_text(encoding="utf-8") == journal_before
    assert machine.backend.notifications == notifications_before
    assert exit_code is None
    assert machine.calls == ["signal_existing_instance"]
    assert machine.server_up

    # 첫 인스턴스는 여전히 자기 저널로 원래 값을 되돌릴 수 있다.
    first.sync(running=False)
    assert machine.backend.registry == original
    assert not machine.journal.exists()


def test_start_on_platform_without_windows_backend_is_unchanged(machine, monkeypatch):
    def unsupported():
        raise gfl2_winsys.WinSysUnsupportedError("Windows가 아니다")

    monkeypatch.setattr(gfl2_winsys, "WindowsBackend", unsupported)

    exit_code = machine.launch()

    assert exit_code is None
    assert machine.calls == ["spawn_api_server", "start_main_application"]
    assert machine.backend.registry == {} and machine.backend.notifications == []


# --- 복구 실패 -------------------------------------------------------------------------------
# 복구가 실패하면 시스템 프록시가 닫힌 포트를 가리킨 채 남을 수 있다. 로컬 API 요청은 시스템 프록시를
# 따르지 않으므로 그 상태에서도 준비 확인이 통과하고 앱이 시작한다.


def _registry_write_fails(machine) -> None:
    machine.backend.fail_on_set = PROXY_ENABLE


def _journal_is_not_json(machine) -> None:
    machine.journal.write_text("{not json", encoding="utf-8")


def _journal_misses_keys(machine) -> None:
    machine.journal.write_text("{}", encoding="utf-8")


def _settings_notification_fails(machine) -> None:
    def broken_notify(_option):
        raise OSError("격리된 WinINet 알림 실패")

    machine.backend.internet_notify = broken_notify


@pytest.mark.parametrize("damage, proxy_left_closed", [
    (_registry_write_fails, True), (_journal_is_not_json, True), (_journal_misses_keys, True),
    (_settings_notification_fails, False),
], ids=["registry_write_fails", "journal_is_not_json", "journal_misses_keys", "settings_notification_fails"])
def test_failed_recovery_does_not_keep_the_app_from_starting(machine, damage, proxy_left_closed):
    machine.backend.registry.update({PROXY_SERVER: ("corp.fixture:3128", REG_SZ), PROXY_ENABLE: (0, REG_DWORD)})
    machine.crash_with_capture_on()
    damage(machine)

    exit_code = machine.launch()  # `sys.exit` 말고는 어떤 예외도 시작 블록 밖으로 나오지 않는다.

    assert machine.requests, "API 서버 준비 확인에 도달하지 않았다"
    assert bool(requests_sent_while_system_proxy_was_closed(machine)) is proxy_left_closed
    assert requests_sent_through_a_proxy(machine) == []
    assert exit_code is None
    assert machine.calls == ["spawn_api_server", "start_main_application"]
    assert machine.dialogs == []


def test_failed_recovery_does_not_end_api_server_that_is_still_alive(machine):
    machine.crash_with_capture_on()
    _journal_is_not_json(machine)
    machine.server_up = True  # 이전 실행의 API 서버는 살아 있다.

    exit_code = machine.launch()

    assert requests_sent_while_system_proxy_was_closed(machine)  # 프록시는 닫힌 포트를 가리킨 채 남았다.
    assert requests_sent_through_a_proxy(machine) == []
    assert exit_code is None
    # 닫힌 프록시 때문에 살아 있는 서버를 죽은 것으로 보고 종료시키지 않는다.
    assert machine.calls == ["start_main_application"]


def test_recovery_leaves_proxy_held_by_another_live_process_alone(machine):
    """단일 인스턴스 판정과 무관하게, 살아 있는 프로세스가 쥔 프록시는 복구가 되돌리지 않는다."""
    original = {PROXY_SERVER: ("corp.fixture:3128", REG_SZ), PROXY_ENABLE: (0, REG_DWORD)}
    machine.backend.registry.update(original)
    holder = machine.running_instance()
    machine.server_up = True
    journal_before = machine.journal.read_text(encoding="utf-8")
    notifications_before = list(machine.backend.notifications)

    exit_code = machine.launch()

    assert machine.backend.registry == OURS
    assert machine.journal.read_text(encoding="utf-8") == journal_before
    assert machine.backend.notifications == notifications_before
    # 살아 있는 캡처 프록시가 잡혀 있어도 로컬 API 요청은 직접 나가고 시작은 이어진다.
    assert machine.requests and requests_sent_through_a_proxy(machine) == []
    assert exit_code is None and machine.calls == ["start_main_application"]

    holder.sync(running=False)
    assert machine.backend.registry == original
    assert not machine.journal.exists()
