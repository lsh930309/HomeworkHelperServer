"""호스트 앱이 로컬 API로 보내는 요청은 시스템 프록시 상태와 무관하게 직접 연결된다는 계약을 검증한다.

소녀전선2 캡처가 켜지면 Windows 시스템 프록시가 캡처 프록시를 가리킨다. 앱 자신의 로컬 API 요청이 그
프록시를 따르면 캡처가 닫히는 순간이나 닫힌 채 남은 뒤에 실패한다. 그래서 앱(GUI 프로세스와 진입 스크립트)의
로컬 API 요청은 프록시가 꺼져 있든, 살아 있든, 닫힌 포트를 가리키든 똑같이 직접 나가야 한다.

확인하는 것
- 경로별로 세 프록시 상태에서 선택된 프록시가 없고, 나간 요청(메서드·경로·제한 시간·헤더·본문)과 결과가
  서로 같다. `ApiClient`와 `BackgroundApiTransport`는 메서드를 자동으로 열거하므로 새 메서드도 대상이 된다.
- 로컬 API를 부르는 앱 파일에 `requests` 직접 호출이 다시 생기지 않는다.

시스템 프록시는 `requests`가 읽는 입구(getproxies·proxy_bypass)에서 흉내 내고, 실제 전송은 어댑터 한 곳에서
막는다. 소켓 연결도 막아 두어 다른 수단으로 나가는 요청은 실제 연결 대신 실패로 드러난다. 실제 레지스트리·
네트워크·API 서버·Qt 창에는 닿지 않는다.
"""
from __future__ import annotations

import ast
import inspect
import json
import socket
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest
import requests
import requests.adapters
import requests.utils

from src.api.client import ApiClient, BackgroundApiTransport
from src.data.data_models import GlobalSettings, ManagedProcess, WebShortcut
from test_gfl2_proxy_startup_scenarios import DEFINITIONS, _NoSleep


CAPTURE_PROXY = "http://127.0.0.1:51515"
LOCAL_API = "http://127.0.0.1:8000"
PROXY_STATES = ("off", "live", "closed")  # 꺼짐 / 살아 있는 캡처 프록시 / 닫힌 포트를 가리킴


def fixture_process() -> ManagedProcess:
    path = r"C:\fixture\GF2\gf2_exilium.exe"
    return ManagedProcess(id="dolls", name="소녀전선2", monitoring_path=path, launch_path=path,
                          last_played_timestamp=123.0)


def fixture_shortcut() -> WebShortcut:
    return WebShortcut(id="shortcut-1", name="바로가기", url="https://fixture.invalid/", refresh_time_str="10:00")


def response_body(method: str, path: str):
    """정상 응답 본문. 호출자가 결과를 모델로 읽는 경로만 그 모양을 맞춘다."""
    bare = path.split("?", 1)[0]
    if bare == "/processes":
        return [] if method == "GET" else fixture_process().to_dict()
    if bare == "/shortcuts" and method == "GET":
        return []
    if bare == "/settings":
        return GlobalSettings().to_dict()
    if bare == "/sessions" and method == "GET":
        return []
    if bare.startswith("/sessions/process/") and not bare.endswith(("/active", "/last")):
        return []
    if bare.startswith("/sessions"):
        return {"id": 7, "process_id": "dolls", "process_name": "소녀전선2", "start_timestamp": 100.0}
    if bare.startswith("/api/gui/"):
        return {"ok": True, "db_ready": True}
    return {}


def describe(value) -> str:
    if value is None or isinstance(value, bool):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return f"{type(value).__name__}({len(value)})"
    status = getattr(value, "status_code", None)
    return type(value).__name__ if status is None else f"{type(value).__name__}({status})"


def install_wire(patch) -> SimpleNamespace:
    """시스템 프록시 상태를 바꿔 가며 나간 요청을 기록하는 전송 대역."""
    state = SimpleNamespace(proxy="off", recording=False, sent=[])
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "HH_API_PORT"):
        patch.delenv(name, raising=False)
        patch.delenv(name.lower(), raising=False)

    def system_proxies() -> dict[str, str]:
        if state.proxy == "off":
            return {}
        return {"http": CAPTURE_PROXY, "https": CAPTURE_PROXY, "ftp": CAPTURE_PROXY}

    default_headers = requests.utils.default_headers()

    def send(_adapter, request, **kwargs):
        assert request.url.startswith(LOCAL_API + "/"), "로컬 API가 아닌 주소로 요청했다"
        path = request.url[len(LOCAL_API):]
        proxy = requests.utils.select_proxy(request.url, kwargs.get("proxies"))
        if state.recording:
            headers = {name: value for name, value in request.headers.items() if default_headers.get(name) != value}
            body = request.body.decode() if isinstance(request.body, bytes) else request.body
            state.sent.append(SimpleNamespace(
                proxy=proxy, shape=(request.method, path, kwargs.get("timeout"), headers, body)))
        if proxy is not None and state.proxy == "closed":
            raise requests.exceptions.ProxyError("닫힌 프록시로 보낸 요청")
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(response_body(request.method, path)).encode()
        response.headers["Content-Type"] = "application/json"
        response.url = request.url
        response.request = request
        return response

    def no_socket(*_args, **_kwargs):
        raise AssertionError("실제 소켓 연결을 시도했다")

    patch.setattr(requests.utils, "getproxies", system_proxies)
    patch.setattr(requests.utils, "proxy_bypass", lambda _host: False)
    patch.setattr(requests.adapters.HTTPAdapter, "send", send)
    for name in ("connect", "connect_ex"):
        patch.setattr(socket.socket, name, no_socket)
    patch.setattr(socket, "create_connection", no_socket)
    patch.setattr(socket, "getaddrinfo", no_socket)
    return state


# --- 호출 경로 ---------------------------------------------------------------------------------
# 경로마다 "준비"(기록하지 않음, 프록시 꺼짐)와 "호출"을 나눈다.


def synthesize(parameter: inspect.Parameter):
    """필수 매개변수에 넣을 고정 값. 이름을 먼저 보고 주석을 본다."""
    by_name = {
        "process": fixture_process, "updated_process": fixture_process,
        "shortcut": fixture_shortcut, "updated_shortcut": fixture_shortcut,
        "updated_settings": GlobalSettings,
        "running_process_ids": lambda: ["dolls"],
        "payload": lambda: {"provider": "fixture", "status": "ok"},
        "data": lambda: {"fixture": 1},
        "path": lambda: "/fixture/path", "method": lambda: "GET", "timeout": lambda: 3.0,
        "response": _plain_response, "error": lambda: RuntimeError("fixture"), "result": dict,
    }
    if parameter.name in by_name:
        return by_name[parameter.name]()
    annotation = str(parameter.annotation)
    for marker, value in (("bool", True), ("int", 7), ("float", 1.5), ("str", "fixture"), ("dict", {}), ("list", [])):
        if marker in annotation:
            return value
    raise AssertionError(f"매개변수 값을 정하지 못했다: {parameter.name}: {annotation}")


def _plain_response() -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    return response


def call_with_required_arguments(function):
    positional, keyword = [], {}
    for parameter in inspect.signature(function).parameters.values():
        if parameter.default is not inspect.Parameter.empty or parameter.kind in (
                inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY:
            keyword[parameter.name] = synthesize(parameter)
        else:
            positional.append(synthesize(parameter))
    return function(*positional, **keyword)


def own_methods(owner: type) -> list[str]:
    return sorted(name for name, member in vars(owner).items() if inspect.isfunction(member) and name != "__init__")


# 메모리만 읽거나 응답을 해석할 뿐 요청을 보내지 않는 ApiClient 메서드.
CLIENT_MEMORY_ONLY = {
    "_raise_for_status", "_record_connection_error", "pop_latest_beholder_incident", "_beholder_headers",
    "_clear_pending_override", "_remember_override_token", "get_process_by_id", "get_web_shortcut_by_id",
}


def client_flags(client: ApiClient) -> str:
    """반환값에 드러나지 않는 실패 흔적. 요청 실패를 삼키는 메서드의 결과를 구분한다."""
    flags = ""
    if client.latest_beholder_incident is not None:
        flags += "+incident"
    if client.connection_errors:
        flags += f"+connection_errors={len(client.connection_errors)}"
    return flags


def client_case(name: str, *args, **kwargs):
    def prepare(_patch):
        client = ApiClient()
        client.app_instance_id = "fixture-instance"
        method = getattr(client, name)

        def invoke():
            try:
                result = method(*args, **kwargs) if args or kwargs else call_with_required_arguments(method)
            except Exception as error:
                return f"raises {type(error).__name__}" + client_flags(client)
            return describe(result) + client_flags(client)
        return invoke
    return prepare


def client_startup_case(_patch):
    def invoke():
        client = ApiClient()  # 기동 때 프로세스·바로가기·설정을 읽는다.
        return describe(client) + client_flags(client)
    return invoke


def transport_case(name: str):
    def prepare(_patch):
        method = getattr(BackgroundApiTransport(), name)
        return lambda: call_with_required_arguments(method)
    return prepare


class Widget:
    """대화상자가 만지는 위젯 대역. 모르는 호출은 아무 일도 하지 않고 None을 돌려준다."""

    def __getattr__(self, _name: str):
        return lambda *_args, **_kwargs: None

    def isChecked(self) -> bool:
        return True

    def currentRow(self) -> int:
        return 0

    def item(self, _row: int, _column: int):
        return SimpleNamespace(text=lambda: "device-1", data=lambda _role: True)


class Borrowed:
    """창·대화상자를 만들지 않고 그 메서드만 빌려 쓴다. 없는 속성은 원래 클래스의 함수를 묶거나 위젯 대역을 준다."""

    def __init__(self, owner: type, **attributes) -> None:
        self.__dict__.update(attributes, _owner=owner)

    def __getattr__(self, name: str):
        member = getattr(self._owner, name, None)
        return MethodType(member, self) if inspect.isfunction(member) else Widget()


def dialog_case(name: str):
    def prepare(patch):
        from src.gui import dialogs

        warnings, results = [], []
        patch.setattr(dialogs, "QMessageBox", SimpleNamespace(
            warning=lambda _parent, title, *_rest: warnings.append(title),
            information=lambda *_args: None,
        ))

        def run_worker(task_name, task):
            # 실제 대화상자는 작업 스레드에서 난 예외를 실패 신호로 바꿔 화면에 적는다.
            try:
                results.append(f"{task_name}:{describe(task())}")
            except Exception as error:
                results.append(f"{task_name}:raises {type(error).__name__}")

        dialog = Borrowed(dialogs.RemoteSettingsDialog, base_url=LOCAL_API, _start_worker=run_worker,
                          data_manager=SimpleNamespace(base_url=None))

        def invoke():
            getattr(dialog, name)()
            return " ".join([*results, *(f"warning:{title}" for title in warnings)]) or "no_effect"
        return invoke
    return prepare


def pairing_case(_patch):
    from src.gui.main_window import MainWindow

    window = Borrowed(MainWindow, data_manager=SimpleNamespace(base_url=None))
    return lambda: window._request_remote_pairing_code()


def entry_case(name: str):
    def prepare(_patch):
        namespace = {"__name__": "homework_helper_entry_under_test"}
        exec(DEFINITIONS, namespace)
        namespace["time"] = _NoSleep()
        return namespace[name]
    return prepare


def history_case(*arguments):
    def prepare(_patch):
        from src.core.gacha_collection import request_history

        return lambda: request_history(*arguments)
    return prepare


def shared_passage_case(_patch):
    from src.api.runtime_config import local_api_request

    return lambda: local_api_request("GET", LOCAL_API + "/fixture/path", timeout=3)


DIALOG_REQUESTS = (
    "_refresh_remote_logging_config", "_save_remote_logging_config", "_issue_pairing_code", "_refresh_devices",
    "_revoke_selected_device", "_purge_revoked_devices", "_refresh_tailscale", "_ensure_tailscale",
    "_tailscale_up", "_tailscale_down", "_refresh_power_setup",
)
CASES = {
    "local_api_request": shared_passage_case,
    "ApiClient()": client_startup_case,
    **{f"ApiClient.{name}": client_case(name)
       for name in own_methods(ApiClient) if name not in CLIENT_MEMORY_ONLY},
    "ApiClient.save_global_settings[dialog]": client_case(
        "save_global_settings", GlobalSettings(), actor="global_settings_dialog"),
    "ApiClient.get_provider_credential_health[provider]": client_case("get_provider_credential_health", "hoyolab"),
    **{f"BackgroundApiTransport.{name}": transport_case(name) for name in own_methods(BackgroundApiTransport)},
    **{f"RemoteSettingsDialog.{name}": dialog_case(name) for name in DIALOG_REQUESTS},
    "MainWindow._request_remote_pairing_code": pairing_case,
    "entry._server_health_payload": entry_case("_server_health_payload"),
    "entry._is_existing_server_alive": entry_case("_is_existing_server_alive"),
    "entry.wait_for_server_ready": entry_case("wait_for_server_ready"),
    "request_history[get]": history_case("/api/gacha-history/targets"),
    "request_history[post]": history_case("/api/gacha-history/collect", {"game": "gfl2"}),
}


def run_case(key: str, *, proxy: str = "off") -> SimpleNamespace:
    with pytest.MonkeyPatch.context() as patch:
        state = install_wire(patch)
        invoke = CASES[key](patch)
        state.proxy, state.recording = proxy, True
        try:
            result = invoke()
        except Exception as error:
            outcome = f"raises {type(error).__name__}"
        else:
            outcome = result if isinstance(result, str) else describe(result)
        return SimpleNamespace(outcome=outcome, proxies=[item.proxy for item in state.sent],
                               shapes=[item.shape for item in state.sent])


# --- P. 세 프록시 상태에서 똑같이 직접 연결 ------------------------------------------------------


@pytest.mark.parametrize("key", sorted(CASES))
def test_local_request_is_direct_and_identical_in_every_proxy_state(key):
    observed = {proxy: run_case(key, proxy=proxy) for proxy in PROXY_STATES}

    assert observed["off"].proxies, "이 경로가 요청을 보내지 않았다"
    for proxy, run in observed.items():
        assert [item for item in run.proxies if item is not None] == [], f"프록시 상태 {proxy}에서 프록시를 탔다"
    assert observed["live"].shapes == observed["off"].shapes
    assert observed["closed"].shapes == observed["off"].shapes
    # 프록시 오류가 호출자의 결과로 새지 않는다.
    assert {proxy: run.outcome for proxy, run in observed.items()} == dict.fromkeys(PROXY_STATES, observed["off"].outcome)
    assert not observed["off"].outcome.startswith("raises AssertionError")


@pytest.mark.parametrize("name", sorted(CLIENT_MEMORY_ONLY))
def test_memory_only_client_helpers_send_nothing(name):
    assert name in own_methods(ApiClient)
    with pytest.MonkeyPatch.context() as patch:
        state = install_wire(patch)
        client = ApiClient()
        state.recording = True
        call_with_required_arguments(getattr(client, name))
        assert state.sent == []


# --- G. 구조 회귀 ------------------------------------------------------------------------------

LOCAL_API_CALLERS = (
    Path("src/api/runtime_config.py"), Path("src/api/client.py"), Path("src/core/gacha_collection.py"),
    Path("homework_helper.pyw"),
    *sorted(Path("src/gui").rglob("*.py")),
)
REQUESTS_ENTRY_POINTS = {"get", "post", "put", "patch", "delete", "head", "options", "request", "Session", "session"}
# (파일, 함수) 단위로 허용하는 직접 사용. 공용 통로 정의와 외부 서버로 가는 요청만 둔다.
ALLOWED_DIRECT_REQUESTS = {
    ("src/api/runtime_config.py", "local_api_request"),  # 로컬 API 요청의 공용 통로
    ("src/gui/main_window.py", "IconDownloader.run"),    # 웹 바로가기 아이콘을 외부 사이트에서 받는다.
}


def direct_requests_uses(path: Path) -> list[tuple[str, str, int]]:
    """파일에서 `requests`의 요청 진입점을 직접 쓰는 곳을 (파일, 함수, 줄)로 돌려준다."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    aliases, found = {"requests"}, []

    def visit(node, scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = [*scope, node.name]
        if isinstance(node, ast.Import):
            aliases.update(alias.asname or alias.name for alias in node.names if alias.name == "requests")
        elif isinstance(node, ast.ImportFrom) and node.module == "requests":
            if any(alias.name in REQUESTS_ENTRY_POINTS for alias in node.names):
                found.append((path.as_posix(), ".".join(scope) or "<module>", node.lineno))
        elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
              and node.value.id in aliases and node.attr in REQUESTS_ENTRY_POINTS):
            found.append((path.as_posix(), ".".join(scope) or "<module>", node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, [])
    return found


def test_local_api_callers_do_not_use_requests_directly():
    """로컬 API 요청은 공용 통로로만 보낸다.

    대상 파일 안에서 외부 서버로 가는 요청을 새로 쓰면 이 검사가 실패한다. 그때는 허용 목록에 그 함수를 넣는다.
    대상 파일 밖의 호출과 `requests`가 아닌 수단으로 쓴 호출은 이 검사가 보지 못한다.
    """
    unexpected = [use for path in LOCAL_API_CALLERS for use in direct_requests_uses(path)
                  if (use[0], use[1]) not in ALLOWED_DIRECT_REQUESTS]
    assert unexpected == []
