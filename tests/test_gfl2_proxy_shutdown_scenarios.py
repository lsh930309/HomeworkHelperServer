"""소녀전선2 종료 뒤 시스템 프록시가 닫힌 캡처 프록시를 가리킨 채 남지 않는다는 계약을 검증한다.

사고 흐름: 소녀전선2를 끄고 곧바로 다른 게임을 켰는데, 캡처 프록시가 다음 heartbeat 응답 때에야 꺼져
그 게임이 닫힌 프록시 주소를 붙잡았다. 여기서는 세 가지 요구를 사용자 흐름으로 확인한다.

1. 등록된 소녀전선2가 더 이상 실행 중이 아님을 감지한 처리에서 곧바로 캡처를 끄고 프록시를 되돌린다.
   켜는 것은 수집 동의를 다시 확인한 heartbeat 응답 뒤에만 한다.
2. 창 활성화가 돌고 있는 타이머의 남은 시간을 처음으로 되돌리지 않는다.
3. 시스템 프록시가 잡혀 있어도 앱의 백그라운드 전송이 자기 로컬 API로 보내는 요청은 그 프록시를 거치지 않는다.
4. DB 복원 준비로 등록 게임 감시를 멈추는 동안에는 캡처 프록시를 켜 둔 채로 두지 않는다.

실제 레지스트리·시스템 프록시·인증서 저장소·게임·API 서버에는 닿지 않는다. 메인 창과 `Gfl2Runtime`은
실제 코드를 쓰고, 캡처·프록시·백엔드는 `test_gfl2_runtime`의 가짜 객체, HTTP는 전송 한 곳에서 막는다.
게임이 실제로 프록시 주소를 붙잡는 동작과 WinINet 알림은 이 검사의 범위 밖이다.
"""
from __future__ import annotations

import json
import logging
import os
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import requests
import requests.adapters
import requests.utils
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from src.core.process_monitor import DetectedRuntimeProcess, ProcessScanSnapshot
from src.data.data_models import ManagedProcess
from src.gui.power_events import DesiredTimerRegistry, PowerResumeEvent
from src.gui.work_coordinator import WorkResult
from test_gfl2_runtime import build as build_runtime
from test_gui_layout import _FakeApiClient, _patch_main_window_deps, _stop_window


RUNTIME_LOGGER = "src.core.gfl2_runtime"
CONSENT = {"server": "haoplay-kr", "uid": "123456"}
CAPTURE_PORT = 51515  # test_gfl2_runtime.FakeCapture가 돌려주는 포트


def forbidden(*_args, **_kwargs):
    raise AssertionError("실제 네트워크·미디어·Windows 접근은 허용하지 않는다")


def registration(process_id: str, executable: str, preset: str | None = None) -> ManagedProcess:
    path = rf"C:\fixture\{process_id}\{executable}"
    return ManagedProcess(id=process_id, name=process_id, monitoring_path=path, launch_path=path,
                          user_preset_id=preset)


def instance(process_id: str, pid: int, started: float) -> DetectedRuntimeProcess:
    return DetectedRuntimeProcess(process_id, pid, rf"C:\fixture\{process_id}.exe", started)


# 등록된 프로세스의 실행 인스턴스. 같은 등록의 다른 pid·시작 시각은 다시 실행한 게임이다.
DOLLS = instance("dolls", 4242, 100.0)
DOLLS_AGAIN = instance("dolls", 5151, 400.0)
DOLLS_ALT = instance("dolls-alt", 4343, 110.0)
OTHER = instance("other", 6001, 120.0)


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def open_host(app, monkeypatch, tmp_path, caplog):
    """기동이 끝난 실제 메인 창과 실제 수집 런타임을 가짜 캡처·프록시 위에 올린다."""
    opened = []

    def open_(*extra_registrations, with_runtime: bool = True):
        monkeypatch.setattr(requests.Session, "request", forbidden)
        module = _patch_main_window_deps(monkeypatch, tmp_path)
        monkeypatch.setattr(module, "MediaCenterRuntime", forbidden)
        # 게임 시작을 감지하면 창이 기본 음량·음소거를 적용한다. 실제 오디오 대신 아무 일도 하지 않게 둔다.
        for name in ("get_app_volume", "is_muted", "set_app_volume", "set_mute"):
            monkeypatch.setattr(module.audio_control, name, lambda *_args, **_kwargs: None)
        caplog.set_level(logging.INFO, logger=RUNTIME_LOGGER)
        runtime, capture, proxy, _backend = build_runtime(tmp_path / "runtime")
        if not with_runtime:
            runtime = None
        registrations = [registration("dolls", "gf2_exilium.exe"), registration("other", "other_game.exe"),
                         *extra_registrations]
        view = module.MainWindow(_FakeApiClient(registrations), gfl2_runtime=runtime)
        telemetry, lifecycle = [], []
        # 스레드로 넘어가는 경계만 기록으로 바꾼다. 종료 중·복원 중단 guard는 창의 실제 코드가 판단한다.
        monkeypatch.setattr(view._work_coordinator, "submit_telemetry",
                            lambda key, *_a, **_k: telemetry.append(key) or len(telemetry))
        monkeypatch.setattr(view._work_coordinator, "submit_lifecycle",
                            lambda process_id, _function, command: lifecycle.append((process_id, command.kind)))
        host = SimpleNamespace(view=view, module=module, app=app, runtime=runtime, capture=capture, proxy=proxy,
                               telemetry=telemetry, lifecycle=lifecycle, caplog=caplog, observed_at=1000.0)
        opened.append(view)
        # 기동 정리가 끝나야 프로세스 감시와 heartbeat가 켜진다.
        deliver(host, "startup_reconcile", ())
        assert view.monitor_timer.isActive() and view.runtime_heartbeat_timer.isActive()
        return host

    yield open_
    for view in opened:
        _stop_window(view, app)


@pytest.fixture
def host(open_host):
    return open_host()


def deliver(host, key: str, value) -> None:
    """백그라운드 작업 결과가 GUI 스레드에 도착하는 실제 진입점."""
    host.view._on_background_work_result(WorkResult("telemetry", key, 1, value))


def scan(host, *running: DetectedRuntimeProcess) -> None:
    """1초 주기 프로세스 스캔 결과 한 건. running에 없는 등록 프로세스는 실행 중이 아니다."""
    host.observed_at += 1.0
    deliver(host, "process_scan", ProcessScanSnapshot(tuple(running), host.observed_at))


def heartbeat_response(host, *, consent: bool = True, targets: dict | None = None) -> None:
    """30초 주기 heartbeat가 받아 오는 수집 동의 응답 한 건."""
    if targets is None:
        targets = {"gfl2": dict(CONSENT)} if consent else {}
    deliver(host, "gacha_targets", targets)


def turn_on(host, *running: DetectedRuntimeProcess) -> None:
    """등록된 소녀전선2가 실행 중이고 heartbeat 응답이 동의를 확인해 캡처가 켜진 상태."""
    scan(host, *running)
    heartbeat_response(host)
    assert host.proxy.active and host.capture.running
    assert host.proxy.enabled_ports == [CAPTURE_PORT]


def runtime_records(host, level: int, text: str) -> list[logging.LogRecord]:
    return [record for record in host.caplog.records
            if record.name == RUNTIME_LOGGER and record.levelno == level and text in record.getMessage()]


def restored(host) -> tuple[int, int, int]:
    """(프록시 복원 호출 수, 캡처 정지 수, 중지 로그 수)."""
    return host.proxy.disabled, host.capture.stopped, len(runtime_records(host, logging.INFO, "중지"))


def activate_window(host, monkeypatch) -> None:
    """메인 창이 활성 창이 되었다는 Qt 이벤트 한 건."""
    monkeypatch.setattr(host.view, "isActiveWindow", lambda: True)
    QApplication.sendEvent(host.view, QEvent(QEvent.Type.ActivationChange))


# --- E. 사고 타임라인 -------------------------------------------------------------------------


def test_other_game_started_after_gfl2_exit_sees_restored_proxy(host, monkeypatch):
    h = host
    turn_on(h, DOLLS)
    heartbeats_before = h.telemetry.count("gacha_targets")

    scan(h)  # 소녀전선2 종료를 감지한 스캔
    activate_window(h, monkeypatch)  # 모든 게임이 끝나 메인 창이 다시 표시된다.
    scan(h, OTHER)  # 21초 뒤 다른 게임 실행을 감지한 스캔

    assert not h.proxy.active and not h.capture.running
    assert restored(h) == (1, 1, 1)
    # 그 사이 heartbeat 응답도, 새 heartbeat 전송도 없었다.
    assert h.telemetry.count("gacha_targets") == heartbeats_before
    assert ("dolls", "stop") in h.lifecycle and ("other", "start") in h.lifecycle


# --- A. 종료 감지 즉시 끄기 -------------------------------------------------------------------


def test_exit_detection_restores_proxy_without_heartbeat(host):
    h = host
    turn_on(h, DOLLS)
    scan(h)
    assert not h.proxy.active and not h.capture.running
    assert restored(h) == (1, 1, 1)
    # 종료 기록 제출과 실행 목록 정리는 그대로 일어난다.
    assert h.lifecycle == [("dolls", "start"), ("dolls", "stop")]
    assert "dolls" not in h.view.process_monitor.active_monitored_processes


def test_other_game_start_and_exit_keep_capture_running(host):
    h = host
    turn_on(h, DOLLS)
    scan(h, DOLLS, OTHER)  # 소녀전선2가 도는 중에 다른 게임 시작
    assert h.proxy.active and restored(h) == (0, 0, 0)
    scan(h, DOLLS)  # 다른 게임만 종료
    scan(h, DOLLS)
    assert h.proxy.active and h.capture.running
    assert restored(h) == (0, 0, 0)
    assert ("other", "start") in h.lifecycle and ("other", "stop") in h.lifecycle


@pytest.mark.parametrize("survivor, first_exit", [(DOLLS, DOLLS_ALT), (DOLLS_ALT, DOLLS)])
def test_capture_stays_on_until_last_registered_gfl2_exits(open_host, survivor, first_exit):
    h = open_host(registration("dolls-alt", "launcher_like.exe", preset="gfl2"))
    turn_on(h, DOLLS, DOLLS_ALT)

    scan(h, survivor)  # 둘 중 하나만 종료
    assert h.proxy.active and h.capture.running
    assert restored(h) == (0, 0, 0)
    assert (first_exit.process_id, "stop") in h.lifecycle

    scan(h)  # 남은 하나도 종료
    assert not h.proxy.active and not h.capture.running
    assert restored(h) == (1, 1, 1)


@pytest.mark.parametrize("state", ["no_consent", "consent_not_confirmed_yet"])
def test_exit_detection_while_capture_is_off_does_nothing(host, state):
    h = host
    scan(h, DOLLS)
    if state == "no_consent":
        heartbeat_response(h, consent=False)
    assert not h.proxy.active and h.capture.started == 0
    recovered = h.proxy.recovered

    scan(h)

    assert restored(h) == (0, 0, 0)
    assert h.proxy.recovered == recovered
    assert h.capture.started == 0 and h.proxy.enabled_ports == []
    assert ("dolls", "stop") in h.lifecycle


def test_heartbeat_after_exit_detection_does_not_restore_again(host):
    h = host
    turn_on(h, DOLLS)
    scan(h)
    assert restored(h) == (1, 1, 1)

    heartbeat_response(h)
    scan(h)
    scan(h)
    heartbeat_response(h)

    assert restored(h) == (1, 1, 1)
    assert h.capture.started == 1 and h.proxy.enabled_ports == [CAPTURE_PORT]


def test_start_detection_never_enables_before_heartbeat_response(host):
    h = host
    heartbeat_response(h)  # 게임을 켜기 전에 이미 동의를 알고 있다.
    assert h.capture.started == 0

    scan(h, DOLLS)
    scan(h, DOLLS)
    h.view._send_runtime_heartbeat()  # heartbeat 타이머가 요청만 보낸 시점
    assert h.capture.started == 0 and h.proxy.enabled_ports == []
    assert not h.proxy.active

    heartbeat_response(h)
    assert h.capture.started == 1 and h.proxy.enabled_ports == [CAPTURE_PORT]
    assert h.proxy.active and h.capture.running


@pytest.mark.parametrize("targets", [
    {},
    {"gfl2": {"server": "", "uid": CONSENT["uid"]}},
    {"gfl2": {"server": CONSENT["server"], "uid": ""}},
    {"gfl2": {"server": CONSENT["server"]}},
    {"gfl2": {"uid": CONSENT["uid"]}},
    {"zzz": dict(CONSENT)},
], ids=["no_target", "empty_server", "empty_uid", "missing_uid", "missing_server", "other_game_target"])
def test_heartbeat_response_without_complete_gfl2_target_never_enables(host, targets):
    h = host
    scan(h, DOLLS)
    heartbeat_response(h, targets=targets)
    heartbeat_response(h, targets=targets)
    assert h.capture.started == 0 and h.proxy.enabled_ports == []
    assert not h.proxy.active
    assert restored(h) == (0, 0, 0)


@pytest.mark.parametrize("running", [(), (OTHER,), ("wave",), (OTHER, "wave")],
                         ids=["nothing", "unrelated_game", "other_history_game", "both"])
def test_heartbeat_response_never_enables_while_only_other_games_run(open_host, running):
    """동의가 있어도 등록된 소녀전선2가 실행 중이 아니면 켜지 않는다. 기록 수집 대상인 다른 게임도 마찬가지다."""
    h = open_host(registration("wave", "Wuthering Waves.exe", preset="wuwa"))
    wave = instance("wave", 7001, 130.0)
    others = tuple(wave if item == "wave" else item for item in running)
    scan(h, *others)
    heartbeat_response(h)
    heartbeat_response(h, targets={"gfl2": dict(CONSENT), "wuwa": {"server": "asia", "uid": "799900001"}})
    assert h.capture.started == 0 and h.proxy.enabled_ports == []
    assert not h.proxy.active

    scan(h, DOLLS, *others)
    assert h.capture.started == 0  # 실행 감지만으로는 여전히 켜지 않는다.
    heartbeat_response(h)
    assert h.capture.started == 1 and h.proxy.active


def test_relaunch_is_enabled_again_by_next_heartbeat_response(host):
    h = host
    turn_on(h, DOLLS)
    scan(h)
    assert restored(h) == (1, 1, 1)

    scan(h, DOLLS_AGAIN)  # 다시 실행한 것을 감지한 스캔만으로는 켜지 않는다.
    assert not h.proxy.active and h.capture.started == 1

    heartbeat_response(h)
    assert h.proxy.active and h.capture.running
    assert h.capture.started == 2 and h.proxy.enabled_ports == [CAPTURE_PORT, CAPTURE_PORT]
    assert restored(h) == (1, 1, 1)

    scan(h)  # 두 번째 실행의 종료도 같은 방식으로 끈다.
    assert not h.proxy.active and restored(h) == (2, 2, 2)


def test_instance_replaced_within_one_scan_keeps_capture_running(host):
    """빠른 재시작으로 이전 인스턴스가 사라지고 새 인스턴스가 같은 스캔에 보이면, 실행 중이므로 끄지 않는다.

    여기서 끄면 새 인스턴스가 닫힌 프록시 주소를 붙잡아 같은 사고가 소녀전선2 자신에게 일어난다.
    """
    h = host
    turn_on(h, DOLLS)
    scan(h, DOLLS_AGAIN)
    assert h.proxy.active and h.capture.running
    assert restored(h) == (0, 0, 0)
    assert h.lifecycle == [("dolls", "start"), ("dolls", "stop"), ("dolls", "start")]


def test_consent_withdrawn_while_running_turns_off_on_heartbeat_response(host):
    h = host
    turn_on(h, DOLLS)
    scan(h, DOLLS)
    assert restored(h) == (0, 0, 0)
    heartbeat_response(h, consent=False)
    assert not h.proxy.active and restored(h) == (1, 1, 1)
    scan(h)  # 이미 꺼진 뒤의 종료 감지는 아무것도 더 하지 않는다.
    assert restored(h) == (1, 1, 1)


def test_late_results_after_quit_do_not_restore_twice_or_reenable(host, monkeypatch):
    h = host
    turn_on(h, DOLLS)
    monkeypatch.setattr(h.app, "exit", lambda *_args: None)  # 검사 프로세스의 Qt 앱은 살려 둔다.

    h.view.initiate_quit_sequence()
    assert not h.proxy.active and not h.capture.running
    assert restored(h) == (1, 1, 1)
    recovered = h.proxy.recovered

    scan(h)                # 종료 절차 뒤에 도착한 스캔 결과
    heartbeat_response(h)  # 종료 절차 뒤에 도착한 heartbeat 응답
    scan(h, DOLLS)

    assert restored(h) == (1, 1, 1)
    assert h.proxy.recovered == recovered
    assert h.capture.started == 1 and h.proxy.enabled_ports == [CAPTURE_PORT]


# --- F. DB 복원 준비 중에는 캡처 프록시를 켜 두지 않는다 ---------------------------------------
# 복원 준비는 실행 목록을 비우고 감시·heartbeat를 멈춘다. 그 뒤에는 앱이 소녀전선2 종료를 볼 수 없다.


def runtime_warnings(host) -> list[logging.LogRecord]:
    return [record for record in host.caplog.records
            if record.name == RUNTIME_LOGGER and record.levelno >= logging.WARNING]


def test_restore_preparation_turns_capture_off(host):
    h = host
    turn_on(h, DOLLS)

    assert h.view.prepare_database_restore()

    assert not h.proxy.active and not h.capture.running
    assert restored(h) == (1, 1, 1)
    assert runtime_warnings(h) == []


@pytest.mark.parametrize("state", ["nothing_running", "no_consent", "gfl2_not_running"])
def test_restore_preparation_while_capture_is_off_restores_nothing(host, state):
    h = host
    if state == "no_consent":
        scan(h, DOLLS)
        heartbeat_response(h, consent=False)
    elif state == "gfl2_not_running":
        scan(h, OTHER)
        heartbeat_response(h)
    assert not h.proxy.active and h.capture.started == 0

    assert h.view.prepare_database_restore()

    assert restored(h) == (0, 0, 0)
    assert h.capture.started == 0 and h.proxy.enabled_ports == []
    assert runtime_warnings(h) == []


def test_late_results_after_restore_preparation_never_reenable(host):
    h = host
    turn_on(h, DOLLS)
    assert h.view.prepare_database_restore()
    assert restored(h) == (1, 1, 1)

    scan(h)                # 준비 뒤에 도착한 스캔: 등록 프로세스가 실행 중이 아니다.
    scan(h, DOLLS)         # 준비 뒤에 도착한 스캔: 소녀전선2가 아직 실행 중이다.
    heartbeat_response(h)  # 준비 뒤에 도착한 heartbeat 응답
    h.view._send_runtime_heartbeat()
    heartbeat_response(h)

    assert not h.proxy.active and not h.capture.running
    assert h.capture.started == 1 and h.proxy.enabled_ports == [CAPTURE_PORT]
    assert restored(h) == (1, 1, 1)


def test_repeated_restore_preparation_restores_once(host):
    h = host
    turn_on(h, DOLLS)
    assert h.view.prepare_database_restore()
    assert h.view.prepare_database_restore()
    assert restored(h) == (1, 1, 1)


def test_quit_after_restore_preparation_does_not_restore_again(host, monkeypatch):
    h = host
    turn_on(h, DOLLS)
    assert h.view.prepare_database_restore()
    monkeypatch.setattr(h.app, "exit", lambda *_args: None)  # 검사 프로세스의 Qt 앱은 살려 둔다.

    h.view.initiate_quit_sequence()

    assert restored(h) == (1, 1, 1)
    assert not h.proxy.active and not h.capture.running


def test_restore_preparation_without_runtime_is_unchanged(open_host):
    h = open_host(with_runtime=False)
    scan(h, DOLLS)
    heartbeat_response(h)

    assert h.view.prepare_database_restore()

    assert h.view.process_monitor.active_monitored_processes == {}
    assert not h.view.monitor_timer.isActive() and not h.view.runtime_heartbeat_timer.isActive()
    assert restored(h) == (0, 0, 0)


def test_proxy_restore_failure_does_not_block_restore_preparation(host):
    h = host
    turn_on(h, DOLLS)

    def broken_restore():
        raise OSError("격리된 레지스트리 쓰기 실패")

    h.proxy.disable = broken_restore

    assert h.view.prepare_database_restore()  # 프록시는 DB writer가 아니다. 준비 결과를 막지 않는다.

    assert len(runtime_records(h, logging.WARNING, "복원")) == 1
    assert not h.capture.running and h.capture.stopped == 1
    assert h.view.process_monitor.active_monitored_processes == {}
    assert not h.view.monitor_timer.isActive() and not h.view.runtime_heartbeat_timer.isActive()


# --- B. 복원 실패 -----------------------------------------------------------------------------


def test_restore_failure_on_exit_warns_stops_capture_and_releases_enabled_state(host):
    h = host
    turn_on(h, DOLLS)

    def broken_restore():
        raise OSError("격리된 레지스트리 쓰기 실패")

    h.proxy.disable = broken_restore
    scan(h)  # 예외가 프로세스 상태 처리 밖으로 새지 않는다.

    assert len(runtime_records(h, logging.WARNING, "복원")) == 1
    assert not h.capture.running and h.capture.stopped == 1
    assert ("dolls", "stop") in h.lifecycle
    assert "dolls" not in h.view.process_monitor.active_monitored_processes

    # 켜짐 상태가 풀렸으므로 다시 실행하면 다음 heartbeat 응답에서 새로 켠다.
    scan(h, DOLLS_AGAIN)
    heartbeat_response(h)
    assert h.capture.started == 2 and h.capture.running
    assert h.proxy.enabled_ports == [CAPTURE_PORT, CAPTURE_PORT]


# --- C. 타이머 복원 ---------------------------------------------------------------------------
# 창 활성화는 `restart_desired(rearm_running=False)`, 절전 복귀는 기본 호출을 쓴다.


class ClockTimer:
    """QTimer처럼 start가 남은 시간을 간격 전체로 되돌리는 가상 시계 타이머."""

    def __init__(self, clock: SimpleNamespace) -> None:
        self._clock = clock
        self._deadline: float | None = None

    def start(self, msec: int) -> None:
        self._deadline = self._clock.now + msec

    def stop(self) -> None:
        self._deadline = None

    def isActive(self) -> bool:
        return self._deadline is not None

    def remaining(self) -> float | None:
        return None if self._deadline is None else self._deadline - self._clock.now


@pytest.fixture
def timers():
    clock = SimpleNamespace(now=0.0)
    registry = DesiredTimerRegistry()

    def add(name: str, interval_ms: int, *, enabled: bool = True) -> ClockTimer:
        timer = ClockTimer(clock)
        registry.register(name, timer, interval_ms=interval_ms, enabled=enabled)
        return timer

    return SimpleNamespace(clock=clock, registry=registry, add=add)


BOTH_MODES = pytest.mark.parametrize("mode", [{}, {"rearm_running": False}], ids=["resume", "activation"])


def test_activation_restore_keeps_remaining_time_of_running_timer(timers):
    heartbeat = timers.add("heartbeat", 30_000, enabled=False)
    timers.registry.set_enabled("heartbeat", True)  # 기동 정리가 끝나며 heartbeat가 돌기 시작한다.
    assert heartbeat.remaining() == 30_000

    timers.clock.now += 29_000
    timers.registry.restart_desired(rearm_running=False)
    assert heartbeat.remaining() == 1_000

    # 창이 여러 번 활성화돼도 발화 시점은 밀리지 않는다.
    for _ in range(3):
        timers.clock.now += 300
        timers.registry.restart_desired(rearm_running=False)
    assert heartbeat.remaining() == 100


def test_resume_restore_still_rearms_running_timer_from_full_interval(timers):
    heartbeat = timers.add("heartbeat", 30_000)
    heartbeat.start(30_000)
    timers.clock.now += 29_000

    timers.registry.restart_desired()

    assert heartbeat.remaining() == 30_000


@BOTH_MODES
def test_restore_starts_desired_timer_that_stopped(timers, mode):
    stopped = timers.add("scheduler", 5_000)
    stalled = timers.add("heartbeat", 30_000, enabled=False)
    timers.registry.set_enabled("heartbeat", True)
    stalled.stop()
    timers.clock.now += 400

    timers.registry.restart_desired(**mode)

    assert stopped.remaining() == 5_000
    assert stalled.remaining() == 30_000


@BOTH_MODES
def test_restore_stops_disabled_and_suspended_timers(timers, mode):
    disabled = timers.add("startup_reconcile", 1_000, enabled=False)
    suspended = timers.add("heartbeat", 30_000)
    desired = timers.add("ui_refresh", 1_000)
    timers.registry.suspend("database_restore", ("heartbeat",))
    # 등록부를 거치지 않고 다시 돌기 시작한 타이머도 의도와 다르면 멈춘다.
    disabled.start(1_000)
    suspended.start(30_000)

    timers.registry.restart_desired(**mode)

    assert not disabled.isActive() and not suspended.isActive()
    assert desired.remaining() == 1_000

    timers.registry.restart_desired(**mode)
    assert not disabled.isActive() and not suspended.isActive()


@BOTH_MODES
def test_restore_after_shutdown_starts_nothing(timers, mode):
    running = timers.add("monitor", 1_000)
    stopped = timers.add("scheduler", 5_000)
    running.start(1_000)
    timers.registry.shutdown()
    assert not running.isActive()

    timers.registry.restart_desired(**mode)

    assert not running.isActive() and not stopped.isActive()



def rearm_calls(timer, monkeypatch) -> list[tuple[bool, tuple]]:
    """실제 QTimer에 start가 불린 기록. 돌고 있는 QTimer의 start는 남은 시간을 간격 전체로 되돌린다.

    검사 프로세스는 Qt 이벤트 루프를 돌리지 않아 `remainingTime()`이 경과를 믿을 만하게 반영하지 않는다.
    그래서 남은 시간의 수치 계약은 위의 가상 시계 검사가 맡고, 여기서는 창의 두 경로가 어느 쪽을 쓰는지 본다.
    """
    calls = []
    original = timer.start

    def start(*args):
        calls.append((timer.isActive(), args))
        original(*args)

    monkeypatch.setattr(timer, "start", start)
    return calls


def test_window_activation_does_not_rearm_running_heartbeat(host, monkeypatch):
    heartbeat = host.view.runtime_heartbeat_timer
    assert heartbeat.isActive() and heartbeat.interval() == 30_000
    heartbeat_starts = rearm_calls(heartbeat, monkeypatch)
    monitor_starts = rearm_calls(host.view.monitor_timer, monkeypatch)

    activate_window(host, monkeypatch)
    activate_window(host, monkeypatch)

    assert heartbeat_starts == [] and monitor_starts == []
    assert heartbeat.isActive() and host.view.monitor_timer.isActive()


def test_window_activation_restarts_a_desired_timer_that_stopped(host, monkeypatch):
    heartbeat = host.view.runtime_heartbeat_timer
    heartbeat.stop()  # 돌아야 할 타이머가 멈춘 상태
    heartbeat_starts = rearm_calls(heartbeat, monkeypatch)

    activate_window(host, monkeypatch)

    assert heartbeat_starts == [(False, (30_000,))]
    assert heartbeat.isActive() and heartbeat.interval() == 30_000
    # 기동 정리가 끝나 비활성으로 바뀐 타이머는 다시 살아나지 않는다.
    assert not host.view.startup_reconcile_timer.isActive()


def test_power_resume_still_rearms_running_timers(host, monkeypatch):
    heartbeat = host.view.runtime_heartbeat_timer
    heartbeat_starts = rearm_calls(heartbeat, monkeypatch)
    monitor_starts = rearm_calls(host.view.monitor_timer, monkeypatch)

    host.view._on_native_resume(PowerResumeEvent(time.monotonic()))

    assert heartbeat_starts == [(True, (30_000,))]
    assert monitor_starts == [(True, (1_000,))]
    assert heartbeat.isActive() and host.view.monitor_timer.isActive()
    assert not host.view.startup_reconcile_timer.isActive()


# --- D. 백그라운드 전송의 로컬 API 요청은 시스템 프록시를 거치지 않는다 ---------------------------


SYSTEM_PROXY = f"http://127.0.0.1:{CAPTURE_PORT}"
LOCAL_API = "http://127.0.0.1:8000"


@pytest.fixture
def proxied(monkeypatch):
    """Windows 시스템 프록시가 캡처 프록시 주소로 잡힌 환경을 requests가 읽는 입구에서 흉내 낸다.

    레지스트리 `ProxyServer=127.0.0.1:<port>`는 모든 프로토콜에 같은 프록시가 되고, 기본 우회 목록은
    127.0.0.1을 빼 주지 않는다. 실제 전송은 어댑터 한 곳에서 막고 선택된 프록시만 기록한다.
    """
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "HH_API_PORT"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    system = {"http": SYSTEM_PROXY, "https": SYSTEM_PROXY, "ftp": SYSTEM_PROXY}
    monkeypatch.setattr(requests.utils, "getproxies", lambda: dict(system))
    monkeypatch.setattr(requests.utils, "proxy_bypass", lambda _host: False)
    sent = []

    def send(_adapter, request, **kwargs):
        sent.append(SimpleNamespace(method=request.method, url=request.url,
                                    proxy=requests.utils.select_proxy(request.url, kwargs.get("proxies"))))
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"id": 7}).encode()
        response.headers["Content-Type"] = "application/json"
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return sent


def assert_all_direct(sent, expected_count: int) -> None:
    assert len(sent) == expected_count
    assert all(item.url.startswith(LOCAL_API + "/") for item in sent)
    assert [(item.method, item.url) for item in sent if item.proxy is not None] == []


def test_simulated_system_proxy_is_selected_for_non_local_address(proxied):
    """대조: 이 환경에서 로컬이 아닌 주소는 실제로 시스템 프록시가 선택된다."""
    requests.get("http://fixture.invalid/resource", timeout=1)
    assert [item.proxy for item in proxied] == [SYSTEM_PROXY]


def test_background_transport_requests_bypass_system_proxy(proxied):
    from src.api.client import BackgroundApiTransport

    transport = BackgroundApiTransport()
    transport.post_json("/api/beholder/runtime/heartbeat",
                        {"app_instance_id": "fixture", "runtime_kind": "pyside6", "shutdown": False}, timeout=5.0)
    transport.get_json("/api/gui/ping", timeout=2.0)
    transport.start_session(app_instance_id="fixture", process_id="dolls", process_name="dolls",
                            pid=4242, process_create_time=100.0)
    transport.end_session(session_id=7, end_timestamp=200.0)
    transport.patch_json("/processes/dolls/runtime-state", {"last_played_timestamp": 200.0})
    transport.delete_json("/fixture/resource")

    assert_all_direct(proxied, 6)


def test_gacha_history_exchange_bypasses_system_proxy(proxied):
    from src.core.gacha_collection import request_history

    request_history("/api/gacha-history/targets")
    request_history("/api/gacha-history/fixture", {"game": "gfl2"})

    assert_all_direct(proxied, 2)
