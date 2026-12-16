"""Gfl2Runtime의 수명주기와 reader 기준 seq 불변식을 가짜 캡처·프록시로 검증한다.

실제 Windows 인증서 저장소·시스템 프록시·게임 요청은 이 테스트 범위 밖이다. 그 부분은 가짜 백엔드로
대체하고, 자동 경로가 CA 신뢰 등록(install_ca)을 호출하지 않는다는 점만 확인한다.
"""
from __future__ import annotations

import pytest

from src.core.gfl2_runtime import Gfl2Runtime
from src.core.gfl2_winsys import WinSysUnsupportedError


class FakeCapture:
    """start/stop로 실행 여부만 기록하고, latest는 설정한 (seq, auth)를 since로 걸러 돌려준다."""

    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.running = False
        self._captured: tuple[int, str] | None = None

    def start(self) -> int:
        assert not self.running, "이미 실행 중"
        self.running = True
        self.started += 1
        return 51515

    def stop(self) -> None:
        # 명세상 stop은 캡처한 값을 보존한다.
        if self.running:
            self.running = False
            self.stopped += 1

    def capture(self, seq: int, auth: str) -> None:
        self._captured = (seq, auth)

    def latest(self, since: int | None) -> tuple[int, str] | None:
        if self._captured is None:
            return None
        seq, auth = self._captured
        if since is not None and seq <= since:
            return None
        return seq, auth


class FakeProxy:
    def __init__(self) -> None:
        self.enabled_ports: list[int] = []
        self.disabled = 0
        self.recovered = 0
        self.active = False

    def enable(self, port: int) -> None:
        self.enabled_ports.append(port)
        self.active = True

    def disable(self):
        self.active = False
        self.disabled += 1

    def recover(self):
        self.recovered += 1


class FakeBackend:
    """인증서 저장소 호출만 기록한다. 자동 경로가 여기 손대지 않는지 확인하는 용도."""

    def __init__(self) -> None:
        self.added: list[bytes] = []
        self.contains: list[bytes] = []
        self.deleted: list[bytes] = []

    def cert_add(self, der: bytes) -> bool:
        self.added.append(der)
        return True

    def cert_contains(self, sha1: bytes) -> bool:
        self.contains.append(sha1)
        return False

    def cert_delete(self, sha1: bytes) -> bool:
        self.deleted.append(sha1)
        return True


def active(token: str = "run-1") -> dict:
    return {"game": "gfl2", "server": "kr", "uid": "123", "process_id": "p1",
            "session_id": 1, "runtime_token": token}


def build(tmp_path, calls=None):
    cap, px, be = FakeCapture(), FakeProxy(), FakeBackend()

    def read(auth, act, is_current):
        if calls is not None:
            calls.append((auth, act["runtime_token"]))
        return {"uid": act["uid"], "server": act["server"], "pulls": [{"itemId": "1"}]}

    runtime = Gfl2Runtime(
        tmp_path, capture_factory=lambda d: cap, backend_factory=lambda: be,
        proxy_factory=lambda j, b: px, read_history=read,
    )
    return runtime, cap, px, be


def test_reader_returns_history_when_new_capture_exists(tmp_path):
    calls = []
    runtime, cap, px, _ = build(tmp_path, calls)
    runtime.sync(running=True)
    cap.capture(1, "auth-1")  # enable 뒤 처음 도착한 캡처
    data = runtime.reader(active(), lambda: True)
    assert data == {"uid": "123", "server": "kr", "pulls": [{"itemId": "1"}]}
    assert calls == [("auth-1", "run-1")]


def test_reader_skips_when_no_new_capture(tmp_path):
    calls = []
    runtime, cap, _, _ = build(tmp_path, calls)
    runtime.sync(running=True)
    assert runtime.reader(active(), lambda: True) is None
    assert calls == []


def test_reader_does_not_resave_same_capture(tmp_path):
    calls = []
    runtime, cap, _, _ = build(tmp_path, calls)
    runtime.sync(running=True)
    cap.capture(1, "auth-1")
    assert runtime.reader(active(), lambda: True) is not None
    # 같은 캡처(seq=1)는 기준 seq가 올라가 두 번째 호출에서 다시 저장하지 않는다.
    assert runtime.reader(active(), lambda: True) is None
    assert calls == [("auth-1", "run-1")]


def test_first_capture_after_enable_is_collected(tmp_path):
    """enable 직후 게임이 먼저 /list를 보내 생긴 첫 캡처도 누락 없이 수집된다."""
    calls = []
    runtime, cap, _, _ = build(tmp_path, calls)
    runtime.sync(running=True)  # 이 시점 캡처 없음 → 기준 0
    cap.capture(1, "auth-1")    # 이번 실행의 첫 캡처
    assert runtime.reader(active(), lambda: True) is not None
    assert calls == [("auth-1", "run-1")]


def test_restart_does_not_reuse_previous_run_capture(tmp_path):
    """게임 재시작 후, 이전 실행에서 남은 캡처는 새 실행에 수집되지 않고 새 캡처만 수집된다."""
    calls = []
    runtime, cap, px, _ = build(tmp_path, calls)

    # 실행 1: 캡처 seq=5를 수집한다.
    runtime.sync(running=True)
    cap.capture(5, "auth-run1")
    assert runtime.reader(active("run-1"), lambda: True) is not None

    # 게임 종료 → 캡처값은 보존된다(FakeCapture.stop).
    runtime.sync(running=False)
    assert px.disabled == 1 and cap.stopped == 1

    # 실행 2: enable 시점에 남은 seq=5 위로 기준을 잡아, 이전 캡처는 다시 쓰지 않는다.
    runtime.sync(running=True)
    assert runtime.reader(active("run-2"), lambda: True) is None

    # 이번 실행의 새 캡처(seq=6)는 수집된다.
    cap.capture(6, "auth-run2")
    assert runtime.reader(active("run-2"), lambda: True) is not None
    assert calls == [("auth-run1", "run-1"), ("auth-run2", "run-2")]


def test_lifecycle_enable_once_disable_and_reenable(tmp_path):
    runtime, cap, px, _ = build(tmp_path)
    runtime.sync(running=True)
    runtime.sync(running=True)  # 이미 켜져 있으면 다시 켜지 않는다.
    assert cap.started == 1 and px.enabled_ports == [51515]

    runtime.sync(running=False)
    runtime.sync(running=False)  # 이미 꺼져 있으면 다시 끄지 않는다.
    assert cap.stopped == 1 and px.disabled == 1

    runtime.sync(running=True)  # 재시작 시 다시 켠다.
    assert cap.started == 2 and px.enabled_ports == [51515, 51515]


def test_start_and_shutdown_recover_system_proxy(tmp_path):
    runtime, cap, px, _ = build(tmp_path)
    runtime.start()           # 앱 시작: 이전 실행이 남긴 설정 복원
    runtime.sync(running=True)
    runtime.shutdown()        # 앱 종료: 비활성화 + 복원
    assert px.disabled == 1 and cap.stopped == 1
    # start()와 shutdown() 양쪽에서 recover가 불린다.
    assert px.recovered == 2


def test_disabled_on_non_windows_platform(tmp_path):
    """실제 백엔드가 WinSysUnsupportedError를 던지면 조용히 비활성화되고 예외를 밖으로 내지 않는다."""
    def boom():
        raise WinSysUnsupportedError("not windows")

    runtime = Gfl2Runtime(tmp_path, backend_factory=boom)
    # 어떤 호출도 예외를 던지지 않고, reader는 None을 돌려준다.
    runtime.start()
    runtime.sync(running=True)
    assert runtime.reader(active(), lambda: True) is None
    runtime.sync(running=False)
    runtime.shutdown()


def test_real_default_is_disabled_on_this_platform(tmp_path):
    """이 Mac에서 기본 생성은(실제 WindowsBackend) 자동 수집을 비활성화한다."""
    runtime = Gfl2Runtime(tmp_path)
    runtime.start()
    runtime.sync(running=True)
    assert runtime.reader(active(), lambda: True) is None


def test_auto_path_never_installs_ca(tmp_path):
    """수명주기·reader 자동 경로는 CA 신뢰 등록(install_ca)을 호출하지 않는다."""
    runtime, cap, _, be = build(tmp_path)
    runtime.start()
    runtime.sync(running=True)
    cap.capture(1, "auth-1")
    runtime.reader(active(), lambda: True)
    runtime.sync(running=False)
    runtime.shutdown()
    assert be.added == [] and be.deleted == []


def test_manual_install_uses_backend(tmp_path):
    """수동 install/uninstall만 인증서 저장소를 건드린다(수동 경로가 작동함을 함께 확인)."""
    runtime, _, _, be = build(tmp_path)
    assert runtime.install() is True
    assert len(be.added) == 1
    runtime.uninstall()
    # uninstall은 먼저 존재 여부를 확인한다(FakeBackend.cert_contains=False → 삭제 생략).
    assert be.contains
