#!/usr/bin/env python3
"""Smoke test macOS RemoteDashboardViewModel against a real Remote Agent.

This drives the same ViewModel methods used by SwiftUI buttons while avoiding
fragile GUI click automation. The harness injects an in-memory token store and
runs against a temporary loopback Remote Agent. Tailscale readiness is driven by
a fake CLI and a fake loopback host (``--flow tailscale``); no flow may reach the
real Tailscale CLI, SSH, Moonlight, or the user's SSH authorized_keys.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import plistlib
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MACOS_SOURCE_DIR = PROJECT_ROOT / "clients" / "macos" / "Sources"
REMOTE_MODELS = MACOS_SOURCE_DIR / "RemoteModels.swift"
REMOTE_API_CLIENT = MACOS_SOURCE_DIR / "RemoteAPIClient.swift"
KEYCHAIN_TOKEN_STORE = MACOS_SOURCE_DIR / "KeychainTokenStore.swift"
LOCAL_SSH_KEY_MANAGER = MACOS_SOURCE_DIR / "LocalSSHKeyManager.swift"
LOCAL_POWER_WAKE_MANAGER = MACOS_SOURCE_DIR / "LocalPowerWakeManager.swift"
LOCAL_SSH_POWER_MANAGER = MACOS_SOURCE_DIR / "LocalSSHPowerManager.swift"
LOCAL_MOONLIGHT_MANAGER = MACOS_SOURCE_DIR / "LocalMoonlightManager.swift"
TAILSCALE_DISCOVERY = MACOS_SOURCE_DIR / "TailscaleDiscovery.swift"
REMOTE_CLIENT_CACHE = MACOS_SOURCE_DIR / "RemoteClientCache.swift"
REMOTE_HOST_OBSERVATION = MACOS_SOURCE_DIR / "RemoteHostObservation.swift"
REMOTE_CONNECTION_SUPERVISOR = MACOS_SOURCE_DIR / "RemoteConnectionSupervisor.swift"
REMOTE_SMART_POLL_CONTROLLER = MACOS_SOURCE_DIR / "RemoteSmartPollController.swift"
REMOTE_LOGIN_ITEM_MANAGER = MACOS_SOURCE_DIR / "RemoteLoginItemManager.swift"
REMOTE_UI_TEST_FLAGS = MACOS_SOURCE_DIR / "RemoteUITestFlags.swift"
REMOTE_GLOBAL_SHORTCUT_REGISTRAR = MACOS_SOURCE_DIR / "RemoteGlobalShortcutRegistrar.swift"
REMOTE_VIEW_MODEL = MACOS_SOURCE_DIR / "RemoteDashboardViewModel.swift"
MACOS_SMOKE_SOURCES = (
    REMOTE_MODELS,
    REMOTE_API_CLIENT,
    KEYCHAIN_TOKEN_STORE,
    LOCAL_SSH_KEY_MANAGER,
    LOCAL_POWER_WAKE_MANAGER,
    LOCAL_SSH_POWER_MANAGER,
    LOCAL_MOONLIGHT_MANAGER,
    TAILSCALE_DISCOVERY,
    REMOTE_CLIENT_CACHE,
    REMOTE_HOST_OBSERVATION,
    REMOTE_CONNECTION_SUPERVISOR,
    REMOTE_SMART_POLL_CONTROLLER,
    REMOTE_LOGIN_ITEM_MANAGER,
    REMOTE_UI_TEST_FLAGS,
    REMOTE_GLOBAL_SHORTCUT_REGISTRAR,
    REMOTE_VIEW_MODEL,
)
BLOCKED_EXECUTABLE = "/nonexistent/homeworkhelper-smoke-blocked"


def _production_process_cache_path() -> Path:
    return Path.home() / "Library" / "Application Support" / "HomeworkHelperRemote" / "cache" / "processes.json"


def _file_signature(path: Path) -> tuple[bool, int, int, str]:
    if not path.exists():
        return (False, 0, 0, "")
    data = path.read_bytes()
    stat = path.stat()
    return (True, stat.st_size, stat.st_mtime_ns, hashlib.sha256(data).hexdigest())


def _production_process_cache_signatures() -> dict[str, tuple[bool, int, int, str]]:
    legacy = _production_process_cache_path()
    # Snapshots are named after their Base URL host. Smokes only use loopback hosts, while an
    # installed app may legitimately refresh its own host's snapshot during the run.
    paths = {legacy, *legacy.parent.glob("processes-127.*.json")}
    return {path.name: _file_signature(path) for path in paths}


def _authorized_keys_stat() -> tuple[int, int] | None:
    """Metadata only: the smoke must neither change nor read the user's keys."""
    with contextlib.suppress(FileNotFoundError):
        stat = (Path.home() / ".ssh" / "authorized_keys").stat()
        return (stat.st_size, stat.st_mtime_ns)
    return None


def _assert_production_cache_unchanged(before: dict[str, tuple[bool, int, int, str]]) -> None:
    after = _production_process_cache_signatures()
    if after != before:
        raise RuntimeError(
            "macOS ViewModel smoke mutated a production process cache. "
            f"Tests must use HH_REMOTE_CACHE_DIR, not {_production_process_cache_path().parent}"
        )


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _json_request(method: str, url: str, *, body: dict[str, Any] | None = None, token: str | None = None) -> tuple[int, dict[str, Any]]:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=2) as response:
            payload = response.read().decode("utf-8")
            return response.status, json.loads(payload) if payload else {}
    except HTTPError as exc:
        payload = exc.read().decode("utf-8")
        try:
            parsed = json.loads(payload) if payload else {}
        except json.JSONDecodeError:
            parsed = {"raw": payload}
        return exc.code, parsed


def _wait_for_status(base_url: str, *, timeout_seconds: float) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status, body = _json_request("GET", f"{base_url}/remote/status")
            if status == 200 and body.get("app") == "HomeworkHelper":
                return
            last_error = RuntimeError(f"unexpected status {status}: {body}")
        except (URLError, TimeoutError, ConnectionError) as exc:
            last_error = exc
        time.sleep(0.2)
    raise RuntimeError(f"server did not become ready within {timeout_seconds}s: {last_error}")


def _swift_smoke_source(base_url: str, offline_base_url: str, pairing_code: str, smartthings_cli: str, ssh_key_path: str) -> str:
    source = r'''
        import Foundation
        import SwiftUI

        final class SmokeInMemoryTokenStore: RemoteTokenStore {
            var token = ""
            func load() -> String { token }
            func save(_ token: String) { self.token = token }
            func delete() { token = "" }
        }

        enum RemotePopoverGlassTransparency: String {
            case standard
            case high
        }

        func smokeStep(_ name: String) {
            fputs("step: \(name)\n", stderr)
            fflush(stderr)
        }

        @MainActor
        func waitForAppReady(_ viewModel: RemoteDashboardViewModel) async {
            let deadline = Date().addingTimeInterval(3)
            while Date() < deadline {
                if viewModel.hostObservations.appReady { return }
                try? await Task.sleep(nanoseconds: 100_000_000)
            }
            fatalError("host-change observation did not settle: \(viewModel.hostStatusLabel)")
        }

        @MainActor
        func waitForClosedLoopback(_ viewModel: RemoteDashboardViewModel) async {
            let deadline = Date().addingTimeInterval(3)
            while Date() < deadline {
                if viewModel.hostObservations.pc == .unknown,
                   viewModel.hostObservations.app == .waiting { return }
                try? await Task.sleep(nanoseconds: 100_000_000)
            }
            fatalError("closed-port observation did not settle: \(viewModel.hostStatusLabel)")
        }

        @main
        struct MacOSRemoteViewModelSmoke {
            @MainActor
            static func main() async {
                smokeStep("init")
                guard let home = ProcessInfo.processInfo.environment["CFFIXED_USER_HOME"].map({ NSString(string: $0).resolvingSymlinksInPath }),
                      NSString(string: NSHomeDirectory()).resolvingSymlinksInPath == home,
                      NSString(string: NSString(string: "~").expandingTildeInPath).resolvingSymlinksInPath == home else {
                    fatalError("smoke must not resolve the user's real home directory")
                }
                let stopDelays = RemoteSmartPollController.stopChaseDelaysNanoseconds(refreshAfterMilliseconds: 1200)
                guard RemoteSmartPollController.stopConfirmationTimeoutSeconds == 60,
                      RemoteSmartPollController.launchChaseDelaysNanoseconds(refreshAfterMilliseconds: nil) == [0, 750_000_000, 1_500_000_000, 3_000_000_000],
                      Array(stopDelays.prefix(4)) == [0, 1_200_000_000, 1_500_000_000, 3_000_000_000],
                      stopDelays.dropFirst(4).allSatisfy({ $0 == 5_000_000_000 }),
                      stopDelays.reduce(0, +) >= 60_000_000_000 else {
                    fatalError("stop confirmation must cover a minute without extending launch confirmation")
                }
                let ready = RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .ready)
                let waiting = RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .waiting)
                guard ready.label() == "페어링됨",
                      ready.label(isSyncing: true) == "동기화 중",
                      ready.label(isPaired: false) == "페어링 해제됨",
                      waiting.label() == "호스트 대기",
                      waiting.label(availability: .restarting) == "재시동 대기 중",
                      RemoteHostObservationSnapshot(pc: .reachable, app: .authRejected).label() == "인증 확인 필요",
                      RemoteHostObservationSnapshot(pc: .reachable, apollo: .unavailable).label() == "스트리밍 대기",
                      RemoteHostObservationSnapshot(pc: .unavailable).label() == "Tailscale 오류",
                      RemoteHostObservationSnapshot(pc: .unreachable).label() == "호스트 응답 없음",
                      RemoteHostObservationSnapshot().label(availability: .offlineExpected) == "상태 확인 중" else {
                    fatalError("existing statuses and prelogin observations must keep distinct, concise labels")
                }
                if let suite = ProcessInfo.processInfo.environment["HH_REMOTE_PREFS_SUITE"],
                   let defaults = UserDefaults(suiteName: suite) {
                    defaults.removePersistentDomain(forName: suite)
                    defaults.set("sparkles", forKey: "remote.menuBarIconSymbol")
                }
                defer {
                    if let suite = ProcessInfo.processInfo.environment["HH_REMOTE_PREFS_SUITE"] {
                        UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite)
                    }
                }
                let store = SmokeInMemoryTokenStore()
                let viewModel = RemoteDashboardViewModel(tokenStore: store)
                guard viewModel.menuBarIdleIconSymbol == "sparkles",
                      viewModel.menuBarRunningIconSymbol == "play.circle.fill",
                      viewModel.menuBarOfflineIconSymbol == "power.circle.fill" else {
                    fatalError("stateful menu bar icons should migrate the legacy idle icon and keep state defaults")
                }
                guard viewModel.moonlightSnapshot.readiness == .ready,
                      viewModel.moonlightSnapshot.targetHost?.targetHostArgument == "smoke-moonlight-host" else {
                    fatalError("smoke should use isolated Moonlight overrides instead of reading production Moonlight state")
                }
                viewModel.addDefaultSmartScheduleRule()
                guard viewModel.smartScheduleRules.count == 1,
                      viewModel.smartScheduleRules[0].weekdayDisplay == "월~금",
                      viewModel.smartScheduleRules[0].wakeHost == true else {
                    fatalError("default smart schedule should create a weekday wake macro")
                }
                viewModel.smartScheduleRules.removeAll()
                viewModel.menuBarRunningIconSymbol = "moon.fill"
                guard viewModel.menuBarIconSymbol(for: .running) == "moon.fill" else {
                    fatalError("running menu bar icon should be user-selectable")
                }
                let staminaProgress = RemoteProcess.Progress(
                    kind: "stamina",
                    percentage: 18,
                    displayText: "서버 자원 표시",
                    staminaCurrent: 44,
                    staminaMax: 240,
                    hoyolabGameID: "zzz",
                    resourceIconURL: nil,
                    resourceIconURLs: nil,
                    remainingSeconds: 7200,
                    readyAt: Date().addingTimeInterval(7200).timeIntervalSince1970
                )
                let cycleProgress = RemoteProcess.Progress(
                    kind: "cycle",
                    percentage: 42,
                    displayText: "2시간",
                    staminaCurrent: nil,
                    staminaMax: nil,
                    hoyolabGameID: nil,
                    resourceIconURL: nil,
                    resourceIconURLs: nil,
                    remainingSeconds: 7200,
                    readyAt: Date().addingTimeInterval(7200).timeIntervalSince1970
                )
                viewModel.cycleProgressDisplayMode = .remaining
                guard viewModel.progressMeterDisplayText(staminaProgress) == "서버 자원 표시",
                      viewModel.progressMeterDisplayText(cycleProgress) == "42%",
                      viewModel.trackBadgeDisplayText(staminaProgress) == "2시간",
                      viewModel.trackBadgeDisplayText(cycleProgress) == "2시간" else {
                    fatalError("progress meter should show stamina resources while track badge should show remaining time")
                }
                viewModel.cycleProgressDisplayMode = .readyAt
                guard viewModel.trackBadgeDisplayText(staminaProgress).hasSuffix("완료"),
                      viewModel.trackBadgeDisplayText(cycleProgress).hasSuffix("완료"),
                      viewModel.trackBadgeDisplayText(staminaProgress) != "44/240" else {
                    fatalError("track badge should show ready-at text for all progress kinds when preferred")
                }
                viewModel.baseURLText = "__BASE_URL__"
                viewModel.deviceName = "macos-viewmodel-smoke"
                viewModel.powerConfig.sshKeyPath = "__SMOKE_SSH_KEY__"
                viewModel.powerConfig.smartthingsCLIPath = "__SMARTTHINGS_CLI__"
                viewModel.pairingCode = "__PAIRING_CODE__"

                smokeStep("ssh power acceptance command")
                for action in ["sleep", "shutdown", "restart"] {
                    let command = try! LocalSSHPowerManager.command(for: action)
                    guard command.contains("homework_helper_service.exe"),
                          command.contains("--control power \(action)") else {
                        fatalError("SSH power should use the privilege service control contract")
                    }
                    let accepted = LocalSSHPowerManager.serviceResponse(from:
                        "{\"accepted\":true,\"status\":\"accepted\",\"action\":\"\(action)\"}")
                    guard accepted?.acceptsPower(action: action) == true,
                          accepted?.acceptsPower(action: "wake") == false else {
                        fatalError("power acceptance should match the requested action")
                    }
                }
                guard LocalSSHPowerManager.statusCommand().contains("--control status"),
                      LocalSSHPowerManager.serviceResponse(from:
                        #"{"accepted":true,"status":"ready","user_session_ready":true,"capabilities":["power"]}"#)?.readyForPower == true,
                      LocalSSHPowerManager.serviceResponse(from:
                        #"{"accepted":true,"status":"ready","capabilities":[]}"#)?.readyForPower == false else {
                    fatalError("SSH health should require the service's explicit power capability")
                }
                guard LocalSSHPowerManager.serviceResponse(from:
                        #"{"accepted":false,"status":"accepted","action":"sleep"}"#)?.acceptsPower(action: "sleep") == false,
                      LocalSSHPowerManager.serviceResponse(from: "connection closed") == nil else {
                    fatalError("SSH disconnects and rejected service responses must not imply power acceptance")
                }

                smokeStep("confirmPairing")
                await viewModel.confirmPairing()
                guard !viewModel.tokenText.isEmpty, store.token == viewModel.tokenText else {
                    fatalError("pairing did not save token through injected store: \(viewModel.message)")
                }
                guard viewModel.status?.app == "HomeworkHelper" else {
                    fatalError("pairing refresh did not populate status: \(viewModel.message)")
                }
                guard viewModel.processes.contains(where: { $0.id == "smoke-game" }) else {
                    fatalError("refresh did not populate seeded process list: \(viewModel.message)")
                }
                guard let launchProcess = viewModel.processes.first(where: { $0.id == "smoke-game" }) else {
                    fatalError("seeded process missing before launch")
                }
                smokeStep("unavailable app blocks game launch")
                viewModel.baseURLText = "__OFFLINE_BASE_URL__"
                await viewModel.refresh()
                guard !viewModel.isLaunchEnabled(launchProcess) else {
                    fatalError("game launch should require the current host's app observation")
                }
                viewModel.baseURLText = "__BASE_URL__"
                await viewModel.refresh()
                await waitForAppReady(viewModel)
                let hostLabelBeforeLaunch = viewModel.hostStatusLabel
                smokeStep("launch command scoped mirror")
                await viewModel.launch(launchProcess)
                guard viewModel.hostStatusLabel == hostLabelBeforeLaunch,
                      viewModel.hostStatusLabel == "페어링됨" else {
                    fatalError("launch should not churn the host connection pill: before=\(hostLabelBeforeLaunch) after=\(viewModel.hostStatusLabel)")
                }
                guard viewModel.isLaunchPending(launchProcess) else {
                    fatalError("launch should enter row-scoped pending state instead of global refresh")
                }
                try? await Task.sleep(nanoseconds: 6_000_000_000)
                guard viewModel.menuBarPresentationState() == .idle,
                      viewModel.menuBarIconSymbol(for: .idle) == "sparkles" else {
                    fatalError("online paired host without running games should use the idle menu bar icon")
                }
                viewModel.processes = [
                    RemoteProcess(
                        processID: "sort-hi",
                        name: "힣 테스트",
                        monitoringPath: nil,
                        launchPath: nil,
                        preferredLaunchType: nil,
                        lastPlayedTimestamp: nil,
                        userCycleHours: nil,
                        staminaTrackingEnabled: false,
                        hoyolabGameID: nil,
                        staminaCurrent: nil,
                        staminaMax: nil,
                        staminaUpdatedAt: nil,
                        progress: nil,
                        iconURL: nil,
                        iconURLs: nil,
                        isRunning: false,
                        playedToday: false,
                        statusText: nil
                    ),
                    RemoteProcess(
                        processID: "sort-ga",
                        name: "가 테스트",
                        monitoringPath: nil,
                        launchPath: nil,
                        preferredLaunchType: nil,
                        lastPlayedTimestamp: nil,
                        userCycleHours: nil,
                        staminaTrackingEnabled: false,
                        hoyolabGameID: nil,
                        staminaCurrent: nil,
                        staminaMax: nil,
                        staminaUpdatedAt: nil,
                        progress: nil,
                        iconURL: nil,
                        iconURLs: nil,
                        isRunning: false,
                        playedToday: false,
                        statusText: nil
                    ),
                    RemoteProcess(
                        processID: "sort-na",
                        name: "나 테스트",
                        monitoringPath: nil,
                        launchPath: nil,
                        preferredLaunchType: nil,
                        lastPlayedTimestamp: nil,
                        userCycleHours: nil,
                        staminaTrackingEnabled: false,
                        hoyolabGameID: nil,
                        staminaCurrent: nil,
                        staminaMax: nil,
                        staminaUpdatedAt: nil,
                        progress: nil,
                        iconURL: nil,
                        iconURLs: nil,
                        isRunning: false,
                        playedToday: false,
                        statusText: nil
                    )
                ]
                guard viewModel.displayProcesses.map({ $0.name }) == ["가 테스트", "나 테스트", "힣 테스트"] else {
                    fatalError("displayProcesses should sort game names by Korean dictionary order: \(viewModel.displayProcesses.map { $0.name })")
                }
                viewModel.processes = [
                    RemoteProcess(
                        processID: "running-game",
                        name: "실행 중",
                        monitoringPath: nil,
                        launchPath: nil,
                        preferredLaunchType: nil,
                        lastPlayedTimestamp: nil,
                        userCycleHours: nil,
                        staminaTrackingEnabled: false,
                        hoyolabGameID: nil,
                        staminaCurrent: nil,
                        staminaMax: nil,
                        staminaUpdatedAt: nil,
                        progress: nil,
                        iconURL: nil,
                        iconURLs: nil,
                        isRunning: true,
                        playedToday: false,
                        statusText: "실행 중"
                    )
                ]
                guard viewModel.menuBarPresentationState() == .running else {
                    fatalError("online paired host with any running game should use the running menu bar icon")
                }
                guard viewModel.isStopEnabled(viewModel.processes[0]) else {
                    fatalError("online running game should expose the remote stop action")
                }
                smokeStep("expired stop notice follows fresh runtime state")
                let snapshotClient = RemoteAPIClient(baseURL: URL(string: "__BASE_URL__")!)
                let storedSnapshot = RemoteClientCache.loadProcesses(baseURL: snapshotClient.baseURL)
                let runningSnapshot = viewModel.processes
                viewModel.message = RemoteDashboardViewModel.stopConfirmationExpiredMessage
                await viewModel.applyRemoteProcessSnapshot(runningSnapshot, client: snapshotClient)
                guard viewModel.message == "게임 실행 상태를 갱신했습니다.",
                      viewModel.processes[0].isRunning else {
                    fatalError("fresh running state must retire the old notice without claiming termination")
                }
                viewModel.message = RemoteDashboardViewModel.stopConfirmationExpiredMessage
                await viewModel.applyRemoteProcessSnapshot([], client: snapshotClient)
                guard viewModel.message == "게임 실행 상태를 갱신했습니다.", viewModel.processes.isEmpty else {
                    fatalError("late termination must not leave the old timeout notice")
                }
                viewModel.message = "새 작업 실패: 확인이 필요합니다."
                await viewModel.applyRemoteProcessSnapshot(runningSnapshot, client: snapshotClient)
                guard viewModel.message == "새 작업 실패: 확인이 필요합니다." else {
                    fatalError("runtime observation must not erase a newer action or error")
                }
                await viewModel.applyRemoteProcessSnapshot(storedSnapshot, client: snapshotClient)
                guard RemoteClientCache.loadProcesses(baseURL: URL(string: "__BASE_URL__")).contains(where: { $0.id == "smoke-game" }),
                      RemoteClientCache.loadProcesses(baseURL: URL(string: "__OFFLINE_BASE_URL__")).isEmpty else {
                    fatalError("process snapshots should be stored only for their own host and port")
                }
                guard viewModel.powerSetup != nil else {
                    fatalError("refresh did not populate power setup: \(viewModel.message)")
                }
                guard viewModel.powerConfig.smartthingsDeviceID == "145ad447-9969-4ee7-bda0-1760430d9be1" else {
                    fatalError("SmartThings PC 켜기 device was not auto-selected: \(viewModel.powerConfig.smartthingsDeviceID) message=\(viewModel.message)")
                }
                smokeStep("isolated local wake")
                viewModel.powerConfig.smartthingsDeviceID = "smoke-device"
                guard await viewModel.localWake(), viewModel.message.contains("wake 신호") else {
                    fatalError("local wake did not use the isolated SmartThings executable: \(viewModel.message)")
                }
                smokeStep("unobserved PC must not wake")
                viewModel.baseURLText = "__OFFLINE_BASE_URL__"
                await viewModel.power("wake")
                guard [.unknown, .unavailable].contains(viewModel.hostObservations.pc),
                      viewModel.message.contains("Wake를 중복 전송하지 않습니다") else {
                    fatalError("loopback without PC evidence must not automatically send Wake: \(viewModel.message)")
                }
                viewModel.moonlightBindingEnabled = false
                await viewModel.toggleMoonlightDesktopSession(stopRequested: false)
                guard viewModel.moonlightBindingEnabled,
                      viewModel.message.contains("PC 응답 여부를 확인한 뒤") else {
                    fatalError("Moonlight auto-wake should require current PC evidence: \(viewModel.message)")
                }
                viewModel.baseURLText = "__BASE_URL__"
                await viewModel.refresh()
                await waitForAppReady(viewModel)

                smokeStep("createGameLink")
                viewModel.gameLinkProcessID = "smoke-game"
                viewModel.gameLinkAndroidPackage = "dev.homeworkhelper.remote.viewmodel"
                await viewModel.createGameLink()
                guard let link = viewModel.gameLinks.first(where: { $0.pcProcessID == "smoke-game" && $0.androidPackageName == "dev.homeworkhelper.remote.viewmodel" }) else {
                    fatalError("createGameLink did not refresh created link: \(viewModel.message)")
                }
                guard viewModel.gameLinkAndroidPackage.isEmpty else {
                    fatalError("createGameLink should clear Android package input")
                }

                smokeStep("mobile session")
                await viewModel.startMobileSession(link)
                guard let active = viewModel.activeMobileSession(for: link) else {
                    fatalError("startMobileSession did not add active session: \(viewModel.message)")
                }
                await viewModel.endMobileSession(active)
                guard viewModel.activeMobileSession(for: link) == nil else {
                    fatalError("endMobileSession did not clear active session")
                }

                smokeStep("refresh token")
                let oldToken = viewModel.tokenText
                await viewModel.refreshToken()
                guard !viewModel.tokenText.isEmpty, viewModel.tokenText != oldToken, store.token == viewModel.tokenText else {
                    fatalError("refreshToken did not rotate and persist token: \(viewModel.message)")
                }
                smokeStep("refresh devices")
                await viewModel.refreshDevices()
                guard !viewModel.devices.isEmpty else {
                    fatalError("refreshDevices did not populate devices: \(viewModel.message)")
                }

                smokeStep("closed port connection loss")
                viewModel.baseURLText = "__OFFLINE_BASE_URL__"
                guard viewModel.processes.isEmpty else {
                    fatalError("switching host ports must not reuse another host's process cards")
                }
                viewModel.processes = [
                    RemoteProcess(
                        processID: "offline-yesterday",
                        name: "어제 실행",
                        monitoringPath: nil,
                        launchPath: nil,
                        preferredLaunchType: nil,
                        lastPlayedTimestamp: Date().addingTimeInterval(-36 * 3600).timeIntervalSince1970,
                        userCycleHours: 24,
                        staminaTrackingEnabled: false,
                        hoyolabGameID: nil,
                        staminaCurrent: nil,
                        staminaMax: nil,
                        staminaUpdatedAt: nil,
                        progress: nil,
                        iconURL: nil,
                        iconURLs: nil,
                        isRunning: false,
                        playedToday: true,
                        statusText: "오늘 실행"
                    ),
                    RemoteProcess(
                        processID: "offline-no-timestamp",
                        name: "기록 없음",
                        monitoringPath: nil,
                        launchPath: nil,
                        preferredLaunchType: nil,
                        lastPlayedTimestamp: nil,
                        userCycleHours: 24,
                        staminaTrackingEnabled: false,
                        hoyolabGameID: nil,
                        staminaCurrent: nil,
                        staminaMax: nil,
                        staminaUpdatedAt: nil,
                        progress: nil,
                        iconURL: nil,
                        iconURLs: nil,
                        isRunning: false,
                        playedToday: true,
                        statusText: "오늘 실행"
                    )
                ]
                RemoteClientCache.saveProcesses(viewModel.processes, baseURL: URL(string: "__OFFLINE_BASE_URL__")!)
                await viewModel.refresh()
                await waitForClosedLoopback(viewModel)
                guard viewModel.hostAvailabilityState != .online else {
                    fatalError("closed port refresh should not leave host online")
                }
                guard !viewModel.processes.isEmpty else {
                    fatalError("closed port refresh should preserve cached standalone process cards")
                }
                guard viewModel.hostObservations.pc == .unknown,
                      !viewModel.hostObservations.appReady,
                      viewModel.hostStatusLabel == "서버 응답 없음" else {
                    fatalError("an unavailable loopback app must not claim the PC is powered off")
                }
                guard viewModel.menuBarPresentationState() == .offline,
                      viewModel.menuBarIconSymbol(for: .offline) == "power.circle.fill" else {
                    fatalError("offline standalone mode should use the offline menu bar icon")
                }
                guard viewModel.processes.allSatisfy({ $0.playedToday == false && $0.statusText == "대기" }) else {
                    fatalError("offline standalone process cards should recompute today's badge from lastPlayedTimestamp: \(viewModel.processes)")
                }

                print("macOS RemoteDashboardViewModel smoke passed: processes=\(viewModel.processes.count), game_links=\(viewModel.gameLinks.count), devices=\(viewModel.devices.count), message=\(viewModel.message)")
            }
        }
    '''
    return (
        textwrap.dedent(source)
        .replace("__BASE_URL__", base_url)
        .replace("__OFFLINE_BASE_URL__", offline_base_url)
        .replace("__PAIRING_CODE__", pairing_code)
        .replace("__SMARTTHINGS_CLI__", smartthings_cli)
        .replace("__SMOKE_SSH_KEY__", ssh_key_path)
    )


def _isolated_swift_sources(source_dir: Path, work_dir: Path, *, fake_tailscale: Path, apollo_port: int) -> list[Path]:
    """Copy production sources, replacing only fixed paths that reach real user state.

    A missing replacement point aborts before compiling, so a product change can
    never silently reconnect this smoke to the real CLI or a permission prompt.
    """
    tailscale = json.dumps(str(fake_tailscale))
    blocked = json.dumps(BLOCKED_EXECUTABLE)
    replacements: dict[str, dict[str, str]] = {
        TAILSCALE_DISCOVERY.name: {
            '"/Applications/Tailscale.app/Contents/MacOS/Tailscale"': tailscale,
            '"/usr/local/bin/tailscale"': tailscale,
            '"/opt/homebrew/bin/tailscale"': tailscale,
            '"/bin/zsh"': blocked,
            '"/usr/bin/open"': blocked,
            '"/usr/bin/osascript"': blocked,
            '"/opt/homebrew/bin/brew"': blocked,
            '"/usr/local/bin/brew"': blocked,
            "https://pkgs.tailscale.com/": "http://127.0.0.1:9/",
        },
        LOCAL_MOONLIGHT_MANAGER.name: {
            "AXIsProcessTrustedWithOptions([key: true] as CFDictionary)": "!key.isEmpty",
        },
        # A missing configured CLI would otherwise fall back to a real one or install it.
        LOCAL_POWER_WAKE_MANAGER.name: {
            '"/opt/homebrew/bin/smartthings"': blocked,
            '"/usr/local/bin/smartthings"': blocked,
            '"/opt/homebrew/bin/brew"': blocked,
            '"/usr/local/bin/brew"': blocked,
        },
        LOCAL_SSH_POWER_MANAGER.name: {'"/usr/bin/ssh"': '"/usr/bin/false"'},
        REMOTE_HOST_OBSERVATION.name: {"configuredPort : 47989": f"configuredPort : {apollo_port}"},
    }
    isolated_dir = work_dir / "isolated-sources"
    isolated_dir.mkdir()
    isolated: list[Path] = []
    for source in MACOS_SMOKE_SOURCES:
        text = (source_dir / source.name).read_text(encoding="utf-8")
        for original, replacement in replacements.get(source.name, {}).items():
            if original not in text:
                raise RuntimeError(f"isolation point is missing in {source.name}: {original}")
            text = text.replace(original, replacement)
        target = isolated_dir / source.name
        target.write_text(text, encoding="utf-8")
        isolated.append(target)
    return isolated


def _compile_swift_smoke(source: str, work_dir: Path, *, fake_tailscale: Path, apollo_port: int, source_dir: Path = MACOS_SOURCE_DIR) -> Path:
    smoke_source = work_dir / "MacOSRemoteViewModelSmoke.swift"
    binary = work_dir / "macos-remote-viewmodel-smoke"
    smoke_source.write_text(source, encoding="utf-8")
    sources = _isolated_swift_sources(source_dir, work_dir, fake_tailscale=fake_tailscale, apollo_port=apollo_port)
    compile_cmd = ["swiftc", "-parse-as-library", *map(str, sources), str(smoke_source), "-o", str(binary)]
    compile_result = subprocess.run(compile_cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    if compile_result.returncode != 0:
        raise RuntimeError(f"swiftc failed ({compile_result.returncode}):\n{compile_result.stdout}")
    return binary


def _write_fake_tailscale(directory: Path) -> Path:
    """A CLI whose answer is selected by the ``tailscale-mode`` file beside it."""
    peers = {
        "node-a": {"HostName": "First_Desktop", "DNSName": "first-desktop.fixture.ts.net.", "TailscaleIPs": ["127.1"], "Online": True, "OS": "windows"},
        "node-b": {"HostName": "Second_Desktop", "DNSName": "second-desktop.fixture.ts.net.", "TailscaleIPs": ["127.0.1"], "Online": True, "OS": "windows"},
    }
    own = {"HostName": "fixture-mac", "TailscaleIPs": ["100.64.0.1"]}
    (directory / "ready.json").write_text(json.dumps({"BackendState": "Running", "Self": own, "Peer": peers}), encoding="utf-8")
    (directory / "starting.json").write_text(json.dumps({"BackendState": "NoState", "Self": {}, "Peer": None}), encoding="utf-8")
    (directory / "stopped.json").write_text(json.dumps({"BackendState": "Stopped", "Self": own, "Peer": None}), encoding="utf-8")
    (directory / "tailscale-mode").write_text("ready", encoding="utf-8")
    executable = directory / "tailscale"
    executable.write_text(
        """#!/bin/sh
root=$(dirname "$0")
mode=$(cat "$root/tailscale-mode")
# Each "delay:mode" line answers one status call, so overlapping reads end in a chosen order.
if [ "$1" = status ] && [ -s "$root/tailscale-script" ]; then
  step=$(head -n 1 "$root/tailscale-script")
  tail -n +2 "$root/tailscale-script" > "$root/tailscale-script.next"
  mv "$root/tailscale-script.next" "$root/tailscale-script"
  mode=${step#*:}
fi
printf '%s %s\\n' "$mode" "$*" >> "$root/tailscale.log"
case "$1" in
  version) echo 1.0-fixture; exit 0 ;;
  status) [ -z "$step" ] || sleep "${step%%:*}" ;;
  down) printf stopped > "$root/tailscale-mode"; exit 0 ;;
  ping) [ "$mode" != off ] || { printf 'no reply\\nno reply\\n'; exit 1; }
        [ "$mode" = ready ] || [ "$mode" = slow ] || { echo 'failed to start' >&2; exit 1; }
        echo 'pong from fixture via 127.0.0.1:1 in 1ms'; exit 0 ;;
  *) exit 64 ;;
esac
case "$mode" in
  ready|off) cat "$root/ready.json" ;;
  hang) exec sleep 9 ;;
  slow) sleep 1.5; cat "$root/ready.json" ;;
  starting|stopped) cat "$root/$mode.json" ;;
  *) echo 'failed to connect to local Tailscale service' >&2; exit 1 ;;
esac
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return executable


class _FakeHost(BaseHTTPRequestHandler):
    """Two loopback hosts (127.1 = HOST-A, 127.0.1 = HOST-B) told apart by Host header."""

    root: Path
    lock = threading.Lock()

    def _next_apollo_reply(self) -> tuple[float, str] | None:
        """Pop one scripted ``delay:uuid`` line so overlapping checks can finish in a chosen order."""
        path = self.root / "apollo-script"
        with self.lock:
            script = path.read_text(encoding="utf-8").split()
            if not script:
                return None
            path.write_text("\n".join(script[1:]), encoding="utf-8")
        delay, uuid = script[0].split(":", 1)
        return float(delay), uuid

    def log_message(self, *_args: Any) -> None:
        pass

    def do_GET(self) -> None:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        first = host != "127.0.1"
        second_mode = (self.root / "second-host-mode").read_text(encoding="utf-8")
        first_mode = (self.root / "first-host-mode").read_text(encoding="utf-8")
        with self.lock, (self.root / "requests.log").open("a", encoding="utf-8") as log:
            log.write(f"{host} {self.path}\n")
        if self.path == "/serverinfo":
            uuid = ("HOST-A" if first_mode != "off" else "off") if first else "HOST-B" if second_mode == "ready" else "REPLACED-HOST"
            scripted = self._next_apollo_reply() if first else None
            if scripted:
                time.sleep(scripted[0])
                uuid = scripted[1]
            self._reply(503 if uuid == "off" else 200, f'<root status_code="200"><uniqueid>{uuid}</uniqueid></root>'.encode(), "application/xml")
            return
        if (first and first_mode == "off") or (not first and second_mode != "ready"):
            self._reply(503, b"{}", "application/json")
            return
        if self.path == "/remote/status" and first and first_mode == "slow":
            time.sleep(1.5)
        revision = (self.root / "revision").read_text(encoding="utf-8")
        owner = "A" if first else "B"
        payloads: dict[str, Any] = {
            "/remote/status": {
                "app": "HomeworkHelper", "remote_api_version": "1", "server_time": time.time(), "state_revision": revision,
                "counts": {"processes": 1, "shortcuts": 0, "active_sessions": 0}, "capabilities": {},
            },
            "/remote/dashboard/summary": {
                "range": {"start": "2026-01-01", "end": "2026-01-01"},
                "metrics": {"total_seconds": 0, "daily_average_seconds": 0, "played_days": 0, "session_count": 0},
            },
            "/remote/beholder/incidents": {"incidents": [], "count": 0},
            "/remote/processes": [{"id": "game", "name": f"{owner}-{revision}"}],
            "/remote/game-links": {"links": [], "count": 0},
            "/remote/mobile-sessions/active": {"sessions": [], "count": 0},
            "/remote/devices": {"devices": [], "count": 0},
        }
        payload = payloads.get(self.path)
        self._reply(404 if payload is None else 200, json.dumps({} if payload is None else payload).encode(), "application/json")

    def _reply(self, status: int, body: bytes, content_type: str) -> None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


def _write_moonlight_hosts(path: Path, hosts: list[tuple[str, str, str]]) -> None:
    payload: dict[str, Any] = {"hosts.size": len(hosts)}
    for index, (uuid, hostname, address) in enumerate(hosts, 1):
        prefix = f"hosts.{index}"
        payload.update({
            f"{prefix}.uuid": uuid, f"{prefix}.hostname": hostname, f"{prefix}.localaddress": address,
            f"{prefix}.apps.size": 1, f"{prefix}.apps.1.name": "Desktop", f"{prefix}.apps.1.id": 1,
        })
    path.write_bytes(plistlib.dumps(payload))


# The baseline has no identity comparison, so it reports this rule as a failure instead of not compiling.
IDENTITY_RULES = """
        func identity(uuid: String = "", base: String = "http://one:8000", token: String = "t", ssh: String = "one") -> RemoteHostIdentity {
            RemoteHostIdentity(baseURL: base, moonlightHostUUID: uuid, token: token, sshHost: ssh, sshUser: "u", sshKeyPath: "/k", sshPort: 22)
        }
        check("11", identity().isSameHost(as: identity(uuid: "A")) && identity(uuid: "A").isSameHost(as: identity(uuid: "A"))
                && !identity(uuid: "A").isSameHost(as: identity()) && !identity(uuid: "A").isSameHost(as: identity(uuid: "B"))
                && !identity().isSameHost(as: identity(uuid: "A", base: "http://two:8000"))
                && !identity().isSameHost(as: identity(uuid: "A", token: "other")) && !identity().isSameHost(as: identity(uuid: "A", ssh: "two")),
              "처음 찾은 등록만 같은 호스트로 본다")
"""


def _swift_tailscale_source(port: int, root: Path, *, has_identity_rules: bool) -> str:
    source = r"""
        import AppKit
        import Foundation
        import SwiftUI

        enum RemotePopoverGlassTransparency: String { case standard, high }

        let root = URL(fileURLWithPath: "__ROOT__")
        let first = "http://127.1:__PORT__"
        let second = "http://127.0.1:__PORT__"
        let changedRegistration = "등록 상태가 바뀌었습니다"
        nonisolated(unsafe) var failures = 0

        func setFixture(_ name: String, _ value: String) {
            try! value.write(to: root.appendingPathComponent(name), atomically: true, encoding: .utf8)
        }
        func lines(_ name: String) -> [String] {
            ((try? String(contentsOf: root.appendingPathComponent(name), encoding: .utf8)) ?? "").split(separator: "\n").map(String.init)
        }
        func useRegistrations(_ name: String) {
            try! Data(contentsOf: root.appendingPathComponent(name)).write(to: root.appendingPathComponent("moonlight.plist"), options: .atomic)
        }
        func check(_ scenario: String, _ condition: Bool, _ detail: String) {
            if !condition { failures += 1 }
            print("\(condition ? "PASS" : "FAIL") [\(scenario)] \(detail)")
            fflush(stdout)
        }
        @MainActor
        func until(_ seconds: Double, _ condition: () -> Bool) async -> Bool {
            let deadline = Date().addingTimeInterval(seconds)
            while Date() < deadline {
                if condition() { return true }
                try? await Task.sleep(nanoseconds: 20_000_000)
            }
            return condition()
        }
        @MainActor
        func makeViewModel(_ baseURL: String, savedPower: RemotePowerConfigPayload? = nil) -> RemoteDashboardViewModel {
            let suite = ProcessInfo.processInfo.environment["HH_REMOTE_PREFS_SUITE"]!
            let defaults = UserDefaults(suiteName: suite)!
            defaults.removePersistentDomain(forName: suite)
            defaults.set(baseURL, forKey: "remote.baseURL")
            defaults.set(1, forKey: "remote.mirrorPollIntervalSeconds")
            if let savedPower { defaults.set(try! JSONEncoder().encode(savedPower), forKey: "remote.powerConfig") }
            return RemoteDashboardViewModel(tokenStore: InMemoryTokenStore(initialToken: "fixture-token"))
        }
        // Filling the SSH host after a first refresh starts another check; wait until every check has ended.
        @MainActor
        func settle(_ viewModel: RemoteDashboardViewModel) async {
            var count = -1
            var quietSince = Date()
            _ = await until(12) {
                let current = lines("requests.log").count + lines("tailscale.log").count
                if current != count { count = current; quietSince = Date() }
                return Date().timeIntervalSince(quietSince) > 0.8
            }
        }
        @MainActor
        func settledBeforeTailscale(_ baseURL: String) async -> RemoteDashboardViewModel {
            setFixture("tailscale-mode", "starting")
            let viewModel = makeViewModel(baseURL)
            await viewModel.refresh()
            await settle(viewModel)
            return viewModel
        }
        // A saved SSH host keeps the first refresh from changing the host identity. Without a user, SSH never runs.
        func savedPower() -> RemotePowerConfigPayload {
            var config = RemotePowerConfigPayload()
            config.sshHost = "127.1"
            config.sshKeyPath = root.appendingPathComponent("missing-key").path
            config.smartthingsCLIPath = root.appendingPathComponent("smartthings").path
            config.smartthingsDeviceID = "fixture-device"
            return config
        }
        @MainActor
        func target(_ viewModel: RemoteDashboardViewModel) -> String { viewModel.moonlightSnapshot.targetHost?.uuid ?? "nil" }
        @MainActor
        func summary(_ viewModel: RemoteDashboardViewModel) -> String {
            "target=\(target(viewModel)) apollo=\(viewModel.hostObservations.apollo) app=\(viewModel.hostObservations.app) games=\(viewModel.processes.map(\.name)) base=\(viewModel.baseURLText) help=\(viewModel.moonlightFooterHelp)"
        }

        @main
        struct MacOSRemoteTailscaleSmoke {
            @MainActor
            static func main() async {
                guard let home = ProcessInfo.processInfo.environment["CFFIXED_USER_HOME"].map({ NSString(string: $0).resolvingSymlinksInPath }),
                      NSString(string: NSHomeDirectory()).resolvingSymlinksInPath == home,
                      NSString(string: NSString(string: "~").expandingTildeInPath).resolvingSymlinksInPath == home else {
                    fatalError("smoke must not resolve the user's real home directory")
                }
                print("isolated home confirmed")
                _ = NSApplication.shared
                let scenarios: [(String, @MainActor () async -> Void)] = [
                    ("late", { for unavailable in ["failed", "starting"] { await lateTailscale(unavailable) } }),
                    ("first-click", firstClickAfterReady),
                    ("sync", syncInTheRoundThatFindsTheTarget),
                    ("two-hosts", twoWindowsHosts),
                    ("guidance", guidance),
                    ("host-change", hostChangedDuringCheck),
                    ("overlap", overlappingChecks),
                    ("click-race", firstClickRaces),
                    ("wake-race", wakeRaces),
                    ("pending-wake", checkDuringWakeCommand),
                    ("first-read", failedFirstReadDuringClick),
                    ("deactivate", deactivationDuringSlowRead),
                    ("apollo-recovery", clickAfterApolloRecovers),
                    ("deadline", statusDeadline),
                    ("identity", { identityRules() }),
                ]
                let selected = Set((ProcessInfo.processInfo.environment["HH_SMOKE_SCENARIOS"] ?? "").split(separator: ",").map(String.init))
                guard selected.isSubset(of: scenarios.map(\.0)) else { fatalError("unknown scenario: \(selected)") }
                for (name, run) in scenarios where selected.isEmpty || selected.contains(name) { await run() }
                let suite = ProcessInfo.processInfo.environment["HH_REMOTE_PREFS_SUITE"]!
                UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite)
                print("macOS Tailscale refresh smoke: failures=\(failures)")
                exit(failures == 0 ? 0 : 1)
            }

            @MainActor
            static func lateTailscale(_ unavailable: String) async {
                setFixture("tailscale-mode", unavailable)
                let viewModel = makeViewModel(first)
                viewModel.connectionScreenVisibilityChanged(true)
                await viewModel.bootstrap()
                let connected = await until(3) { viewModel.hostObservations.appReady }
                check("1 \(unavailable)", connected && target(viewModel) == "nil",
                      "앱 연결은 정상이고 Moonlight 대상은 아직 없다: \(summary(viewModel))")
                setFixture("tailscale-mode", "ready")
                let found = await until(8) { target(viewModel) == "HOST-A" && viewModel.hostObservations.canStream }
                check("1 \(unavailable)", found, "재시작 없이 대상과 Apollo가 확인된다: \(summary(viewModel))")
                guard found else { return }
                for outage in ["failed", "starting"] {
                    setFixture("tailscale-mode", outage)
                    let before = lines("tailscale.log").count
                    let lost = await until(4) { target(viewModel) != "HOST-A" || !viewModel.hostObservations.canStream }
                    let read = lines("tailscale.log").dropFirst(before).contains { $0.hasPrefix("\(outage) status") }
                    check("2 \(outage)", !lost && read, "조회 실패 중에도 대상과 관측을 유지한다(실패 조회 발생=\(read)): \(summary(viewModel))")
                }
                setFixture("tailscale-mode", "ready")
                let recovered = await until(5) { viewModel.localTailscale?.running == true && target(viewModel) == "HOST-A" && viewModel.hostObservations.canStream }
                check("2", recovered, "Tailscale이 돌아오면 상태도 복구된다: running=\(String(describing: viewModel.localTailscale?.running)) \(summary(viewModel))")
            }

            // No mirror loop runs here, so the click itself is the first check after readiness.
            @MainActor
            static func firstClickAfterReady() async {
                let viewModel = await settledBeforeTailscale(first)
                setFixture("tailscale-mode", "ready")
                let before = lines("moonlight.log").count
                await viewModel.toggleMoonlightDesktopSession(stopRequested: false)
                let launched = Array(lines("moonlight.log").dropFirst(before))
                check("1 첫 클릭", !viewModel.moonlightFooterHelp.contains(changedRegistration) && launched == ["stream HOST-A Desktop"],
                      "준비 후 첫 ON이 선택한 호스트로 한 번 시작된다: launched=\(launched) \(summary(viewModel))")
            }

            @MainActor
            static func syncInTheRoundThatFindsTheTarget() async {
                for entry in ["mirror", "refresh"] {
                    setFixture("revision", "old")
                    let viewModel = await settledBeforeTailscale(first)
                    setFixture("revision", "new")
                    let before = lines("requests.log").count
                    setFixture("tailscale-mode", "ready")
                    if entry == "mirror" { viewModel.connectionScreenVisibilityChanged(true) }
                    else { await viewModel.refresh() }
                    let done = await until(5) { target(viewModel) == "HOST-A" && viewModel.processes.map(\.name) == ["A-new"] }
                    await settle(viewModel)
                    let rounds = lines("requests.log").dropFirst(before).filter { $0.hasSuffix("/remote/status") }.count
                    check("6 \(entry)", done && rounds == 1 && viewModel.hostObservations.appReady && viewModel.status != nil,
                          "대상이 잡힌 회차에도 새 앱 데이터를 받는다: 확인 횟수=\(rounds) status=\(viewModel.status != nil) \(summary(viewModel))")
                }
            }

            @MainActor
            static func twoWindowsHosts() async {
                for (base, expected) in [(first, "HOST-A"), (second, "HOST-B"), ("http://127.0.0.1:__PORT__", "nil")] {
                    let viewModel = await settledBeforeTailscale(base)
                    setFixture("tailscale-mode", "ready")
                    await viewModel.refresh()
                    await settle(viewModel)
                    let expectedApollo: RemoteApolloObservation = expected == "nil" ? .notConfigured : .ready
                    check("3", target(viewModel) == expected && viewModel.hostObservations.apollo == expectedApollo
                            && viewModel.baseURLText == base && viewModel.localTailscale?.peers.count == 2,
                          "Windows 2대 중 Base URL의 호스트만 선택한다(기대 \(expected)): \(summary(viewModel))")
                }
            }

            @MainActor
            static func guidance() async {
                var messages: [String: String] = [:]
                for mode in ["failed", "starting", "ready"] {
                    setFixture("tailscale-mode", mode)
                    useRegistrations(mode == "ready" ? "unrelated.plist" : "both.plist")
                    let viewModel = makeViewModel(first)
                    await viewModel.refresh()
                    await settle(viewModel)
                    await viewModel.toggleMoonlightDesktopSession(stopRequested: false)
                    messages[mode] = viewModel.moonlightFooterHelp
                }
                useRegistrations("both.plist")
                let missing = messages["ready"]!
                check("4", missing.contains("등록"), "실제로 등록이 없으면 등록을 안내한다: \(missing)")
                for mode in ["failed", "starting"] {
                    let unread = messages[mode]!
                    check("4 \(mode)", unread != missing && unread.contains("Tailscale") && !unread.contains("등록하세요") && !unread.contains("다시 등록"),
                          "Tailscale 정보를 못 읽으면 재등록을 권하지 않는다: \(unread)")
                }
            }

            @MainActor
            static func hostChangedDuringCheck() async {
                for (phase, click) in [("tailscale", false), ("apollo", false), ("tailscale", true), ("apollo", true)] {
                    setFixture("tailscale-mode", "ready")
                    setFixture("second-host-mode", "unavailable")
                    let viewModel = makeViewModel(first)
                    await viewModel.refresh()
                    await settle(viewModel)
                    let launches = lines("moonlight.log").count
                    if phase == "tailscale" { setFixture("tailscale-mode", "slow") }
                    else { setFixture("apollo-script", "1.5:HOST-A") }
                    let running = Task { @MainActor in
                        if click { await viewModel.toggleMoonlightDesktopSession(stopRequested: false) }
                        else { await viewModel.refresh() }
                    }
                    try? await Task.sleep(nanoseconds: 600_000_000)
                    viewModel.baseURLText = second
                    let leaked = await until(4) {
                        viewModel.hostObservations.canStream || viewModel.hostObservations.appReady
                            || viewModel.processes.contains { $0.name.hasPrefix("A-") } || target(viewModel) == "HOST-A"
                    }
                    await running.value
                    await settle(viewModel)
                    check("5 \(phase) \(click ? "ON" : "새로고침")", !leaked && target(viewModel) == "HOST-B" && viewModel.baseURLText == second
                            && viewModel.hostObservations.apollo == .identityMismatch && lines("moonlight.log").count == launches,
                          "이전 호스트의 늦은 결과가 새 호스트에 반영되지 않는다: \(summary(viewModel))")
                    setFixture("apollo-script", "")
                    setFixture("second-host-mode", "ready")
                }
            }

            // The first check has no target; the second finds it while the first still waits for the app.
            @MainActor
            static func overlappingChecks() async {
                let viewModel = await settledBeforeTailscale(first)
                setFixture("first-host-mode", "slow")
                let before = lines("requests.log").count
                let running = Task { @MainActor in await viewModel.refresh() }
                try? await Task.sleep(nanoseconds: 500_000_000)
                setFixture("tailscale-mode", "ready")
                viewModel.connectionScreenVisibilityChanged(true)
                await running.value
                setFixture("first-host-mode", "ready")
                await settle(viewModel)
                let sent = lines("requests.log").dropFirst(before)
                let statuses = sent.filter { $0.hasSuffix("/remote/status") }.count
                let apollo = sent.filter { $0.hasSuffix("/serverinfo") }.count
                check("7 겹친 확인", statuses == 3 && apollo == 2 && target(viewModel) == "HOST-A" && viewModel.hostObservations.canStream,
                      "대상 없이 시작한 확인은 한 번만 다시 조회한다: status=\(statuses)(기대 3) apollo=\(apollo)(기대 2) \(summary(viewModel))")
            }

            @MainActor
            static func firstClickRaces() async {
                // (click reply, overlapping check reply, whether ON may start)
                for (name, script, expected) in [
                    ("클릭이 먼저 끝남", "0.9:HOST-A\n2.6:HOST-A", ["stream HOST-A Desktop"]),
                    ("최신 관측 unavailable", "1.8:HOST-A\n0:off", [String]()),
                    ("최신 관측 identityMismatch", "1.8:HOST-A\n0:REPLACED-HOST", [String]()),
                ] {
                    let viewModel = await settledBeforeTailscale(first)
                    setFixture("tailscale-mode", "ready")
                    setFixture("apollo-script", script)
                    let before = lines("moonlight.log").count
                    let click = Task { @MainActor in await viewModel.toggleMoonlightDesktopSession(stopRequested: false) }
                    try? await Task.sleep(nanoseconds: 450_000_000)
                    viewModel.connectionScreenVisibilityChanged(true)
                    await click.value
                    await settle(viewModel)
                    let launched = Array(lines("moonlight.log").dropFirst(before))
                    let unused = lines("apollo-script").count
                    check("8 \(name)", launched == expected && unused == 0 && !viewModel.moonlightFooterHelp.contains(changedRegistration),
                          "첫 클릭과 다른 확인이 겹친다: launched=\(launched) 남은 응답=\(unused) \(summary(viewModel))")
                    setFixture("apollo-script", "")
                }
            }

            @MainActor
            static func wakeRaces() async {
                for (name, script, hostReturns) in [("클릭이 먼저 끝남", "0.9:off\n2.6:off", false), ("최신 관측에서 PC 응답", "1.8:off\n0:HOST-A", true)] {
                    setFixture("first-host-mode", "off")
                    setFixture("tailscale-mode", "starting")
                    let viewModel = makeViewModel(first)
                    viewModel.powerConfig.smartthingsCLIPath = root.appendingPathComponent("smartthings").path
                    viewModel.powerConfig.smartthingsDeviceID = "fixture-device"
                    await viewModel.refresh()
                    await settle(viewModel)
                    setFixture("tailscale-mode", "off")
                    setFixture("apollo-script", script)
                    let before = lines("smartthings.log").count
                    let click = Task { @MainActor in await viewModel.toggleMoonlightDesktopSession(stopRequested: false) }
                    try? await Task.sleep(nanoseconds: 450_000_000)
                    if hostReturns { setFixture("tailscale-mode", "ready") }
                    viewModel.connectionScreenVisibilityChanged(true)
                    await click.value
                    let wakes = lines("smartthings.log").dropFirst(before).filter { $0.contains("fixture-device") }.count
                    check("9 \(name)", wakes == (hostReturns ? 0 : 1),
                          "꺼진 PC의 첫 ON이 최신 관측에 따라 깨운다: wake=\(wakes) pc=\(viewModel.hostObservations.pc) \(summary(viewModel)) message=\(viewModel.message)")
                    await settle(viewModel)
                }
                setFixture("first-host-mode", "ready")
                setFixture("apollo-script", "")
            }

            @MainActor
            static func checkDuringWakeCommand() async {
                for wakeSucceeds in [true, false] {
                    setFixture("first-host-mode", "off")
                    setFixture("tailscale-mode", "off")
                    setFixture("smartthings-result", "2 \(wakeSucceeds ? 0 : 1)\n")
                    let viewModel = makeViewModel(first, savedPower: savedPower())
                    viewModel.connectionScreenVisibilityChanged(true)
                    await viewModel.bootstrap()
                    let wakesBefore = lines("smartthings.log").count
                    let launchesBefore = lines("moonlight.log").count
                    let click = Task { @MainActor in await viewModel.toggleMoonlightDesktopSession(stopRequested: false) }
                    let commandStarted = await until(5) { lines("smartthings.log").count > wakesBefore }
                    let pingsBefore = lines("tailscale.log").filter { $0.hasPrefix("off ping") }.count
                    viewModel.connectionScreenVisibilityChanged(true)
                    let checked = await until(1.2) { lines("tailscale.log").filter { $0.hasPrefix("off ping") }.count > pingsBefore }
                    try? await Task.sleep(nanoseconds: 400_000_000)
                    let pendingDuringCommand = viewModel.moonlightFooterButtonDisabled
                    await click.value
                    let pendingAfterCommand = viewModel.moonlightFooterButtonDisabled
                    setFixture("tailscale-mode", "ready")
                    setFixture("first-host-mode", "ready")
                    let online = await until(10) { viewModel.hostObservations.canStream && viewModel.hostObservations.appReady }
                    _ = await until(6) { lines("moonlight.log").count > launchesBefore }
                    try? await Task.sleep(nanoseconds: 2_000_000_000)
                    let wakes = lines("smartthings.log").count - wakesBefore
                    let launched = Array(lines("moonlight.log").dropFirst(launchesBefore))
                    let state = "명령 시작=\(commandStarted) 명령 중 확인=\(checked) 대기(명령 중/후)=\(pendingDuringCommand)/\(pendingAfterCommand) 온라인=\(online) wake=\(wakes) launched=\(launched) \(summary(viewModel))"
                    if wakeSucceeds {
                        check("F3 깨우기 성공", commandStarted && checked && online && wakes == 1 && launched == ["stream HOST-A Desktop"],
                              "깨우기 중 다른 확인이 끝나도 부팅 후 한 번 시작한다: \(state)")
                    } else {
                        check("F3 깨우기 실패", commandStarted && checked && online && wakes == 1 && launched.isEmpty && !pendingAfterCommand,
                              "깨우기가 실패하면 대기 동작이 남지 않는다: \(state)")
                    }
                }
                setFixture("smartthings-result", "0 0\n")
            }

            @MainActor
            static func failedFirstReadDuringClick() async {
                setFixture("tailscale-mode", "ready")
                setFixture("tailscale-script", "0.8:failed\n1.6:ready\n")
                let viewModel = makeViewModel(first, savedPower: savedPower())
                let launches = lines("moonlight.log").count
                viewModel.connectionScreenVisibilityChanged(true)
                try? await Task.sleep(nanoseconds: 350_000_000)
                let unread = viewModel.localTailscale == nil
                let click = Task { @MainActor in await viewModel.toggleMoonlightDesktopSession(stopRequested: false) }
                let failedFirst = await until(1.2) { viewModel.localTailscale?.running == false }
                await click.value
                await settle(viewModel)
                let launched = Array(lines("moonlight.log").dropFirst(launches))
                check("F1a", unread && failedFirst && launched == ["stream HOST-A Desktop"],
                      "먼저 끝난 실패 조회가 ON의 정상 조회를 버리지 않는다: 첫 조회 전=\(unread) 실패 먼저=\(failedFirst) launched=\(launched) \(summary(viewModel))")
            }

            @MainActor
            static func deactivationDuringSlowRead() async {
                setFixture("tailscale-mode", "ready")
                let viewModel = makeViewModel(first, savedPower: savedPower())
                await viewModel.refresh()
                await settle(viewModel)
                let wasRunning = viewModel.localTailscale?.running == true
                setFixture("tailscale-script", "2.8:ready\n")
                let before = lines("tailscale.log").count
                viewModel.connectionScreenVisibilityChanged(true)
                try? await Task.sleep(nanoseconds: 350_000_000)
                await viewModel.deactivateLocalTailscale()
                let stopped = viewModel.localTailscale?.running == false
                let revived = await until(4) { viewModel.localTailscale?.running == true }
                let reads = lines("tailscale.log").dropFirst(before).filter { $0.contains(" status") }.count
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                let ended = lines("tailscale.log").dropFirst(before).filter { $0.contains(" status") }.count == reads
                check("F1b", wasRunning && stopped && !revived && ended,
                      "느린 조회가 사용자가 끈 Tailscale을 켜진 상태로 되돌리지 않는다: 이전=\(wasRunning) 끔=\(stopped) 되살아남=\(revived) 종료=\(ended) 조회=\(reads) \(summary(viewModel))")
            }

            @MainActor
            static func clickAfterApolloRecovers() async {
                setFixture("tailscale-mode", "ready")
                setFixture("apollo-script", "0:off")
                let viewModel = makeViewModel(first, savedPower: savedPower())
                await viewModel.refresh()
                await settle(viewModel)
                let storedUnavailable = target(viewModel) == "HOST-A" && viewModel.hostObservations.apollo == .unavailable
                setFixture("apollo-script", "0.9:HOST-A\n2.6:HOST-A")
                let launches = lines("moonlight.log").count
                let click = Task { @MainActor in await viewModel.toggleMoonlightDesktopSession(stopRequested: false) }
                try? await Task.sleep(nanoseconds: 450_000_000)
                viewModel.connectionScreenVisibilityChanged(true)
                await click.value
                let launched = Array(lines("moonlight.log").dropFirst(launches))
                await settle(viewModel)
                check("F2", storedUnavailable && launched == ["stream HOST-A Desktop"],
                      "Apollo가 켜진 뒤 첫 ON이 겹친 확인 때문에 막히지 않는다: 이전 unavailable=\(storedUnavailable) launched=\(launched) \(summary(viewModel))")
                setFixture("apollo-script", "")
            }

            @MainActor
            static func statusDeadline() async {
                setFixture("tailscale-mode", "ready")
                let expected = await TailscaleDiscovery.status()
                var stable = expected.peers.count == 2
                for _ in 0..<5 { stable = await TailscaleDiscovery.status() == expected && stable }
                check("10 순서", stable, "같은 Tailscale 상태는 같은 값으로 읽힌다")
                setFixture("tailscale-mode", "hang")
                let started = Date()
                let hung = await TailscaleDiscovery.status()
                let elapsed = Date().timeIntervalSince(started)
                check("10 제한", elapsed < 6 && !hung.running, "응답 없는 CLI가 확인을 계속 막지 않는다: \(String(format: "%.1f", elapsed))초")
            }

            static func identityRules() {
        __IDENTITY_RULES__
            }
        }
    """
    rules = IDENTITY_RULES if has_identity_rules else 'check("11", false, "isSameHost 없음")'
    return textwrap.dedent(source).replace("__IDENTITY_RULES__", rules).replace("__ROOT__", str(root)).replace("__PORT__", str(port))


def _run_tailscale_flow(source_dir: Path, scenarios: str = "") -> int:
    production_cache_signature = _production_process_cache_signatures()
    with tempfile.TemporaryDirectory(prefix="hh-macos-tailscale-smoke-") as temp_root:
        root = Path(temp_root).resolve()
        fake_tailscale = _write_fake_tailscale(root)
        for name, value in {"revision": "old", "second-host-mode": "ready", "first-host-mode": "ready", "apollo-script": "", "tailscale-script": "", "smartthings-result": "0 0\n"}.items():
            (root / name).write_text(value, encoding="utf-8")
        # Registrations hold no address that matches a Base URL: only Tailscale names link them.
        _write_moonlight_hosts(root / "both.plist", [("HOST-B", "Second_Desktop", "192.0.2.20"), ("HOST-A", "First_Desktop", "192.0.2.10")])
        _write_moonlight_hosts(root / "unrelated.plist", [("HOST-C", "Unrelated", "192.0.2.30")])
        _write_moonlight_hosts(root / "moonlight.plist", [("HOST-B", "Second_Desktop", "192.0.2.20"), ("HOST-A", "First_Desktop", "192.0.2.10")])
        (root / "home").mkdir()
        fake_smartthings = root / "smartthings"
        fake_smartthings.write_text(
            '#!/bin/sh\nroot=$(dirname "$0")\nprintf \'%s\\n\' "$*" >> "$root/smartthings.log"\n'
            'read -r delay status < "$root/smartthings-result"\nsleep "$delay"\nexit "$status"\n',
            encoding="utf-8",
        )
        fake_smartthings.chmod(0o755)
        fake_moonlight = root / "moonlight"
        fake_moonlight.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$(dirname "$0")/moonlight.log"\n', encoding="utf-8")
        fake_moonlight.chmod(0o755)
        server = ThreadingHTTPServer(("127.0.0.1", 0), type("FakeHost", (_FakeHost,), {"root": root}))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            has_identity_rules = "func isSameHost(" in (source_dir / REMOTE_HOST_OBSERVATION.name).read_text(encoding="utf-8")
            binary = _compile_swift_smoke(_swift_tailscale_source(port, root, has_identity_rules=has_identity_rules), root, fake_tailscale=fake_tailscale, apollo_port=port, source_dir=source_dir)
            env = os.environ.copy()
            env.pop("HH_REMOTE_SMARTTHINGS_CLI_PATHS", None)
            env.update(
                {
                    "HH_SMOKE_SCENARIOS": scenarios,
                    # Foundation resolves the home directory from CFFIXED_USER_HOME, not HOME.
                    "HOME": str(root / "home"),
                    "CFFIXED_USER_HOME": str(root / "home"),
                    "HH_REMOTE_CACHE_DIR": str(root / "remote-client-cache"),
                    "HH_REMOTE_PREFS_SUITE": f"dev.homeworkhelper.remote.smoke.{os.getpid()}",
                    "HH_REMOTE_NO_EXTERNAL_STATE": "1",
                    "HH_REMOTE_MOONLIGHT_APP_PATHS": str(fake_moonlight),
                    "HH_REMOTE_MOONLIGHT_PREFS_PATH": str(root / "moonlight.plist"),
                    "HH_REMOTE_MOONLIGHT_IGNORE_RUNNING_APPS": "1",
                }
            )
            try:
                result = subprocess.run([str(binary)], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False, timeout=180)
            except subprocess.TimeoutExpired as exc:
                output = exc.stdout or b""
                print(output.decode("utf-8", errors="replace") if isinstance(output, bytes) else output)
                raise RuntimeError(f"Tailscale refresh smoke timed out after {exc.timeout}s") from exc
            print(result.stdout.strip())
            return 0 if result.returncode == 0 else 1
        except RuntimeError as exc:
            print(f"macOS Tailscale refresh smoke failed: {exc}", file=sys.stderr)
            return 1
        finally:
            server.shutdown()
            server.server_close()
            _assert_production_cache_unchanged(production_cache_signature)


def _compile_and_run_swift_smoke(base_url: str, offline_base_url: str, pairing_code: str, smartthings_cli: str, ssh_key_path: str, work_dir: Path, env: dict[str, str]) -> None:
    binary = _compile_swift_smoke(
        _swift_smoke_source(base_url, offline_base_url, pairing_code, smartthings_cli, ssh_key_path),
        work_dir,
        fake_tailscale=work_dir / "tailscale",
        apollo_port=47989,
    )
    try:
        run_result = subprocess.run([str(binary)], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False, timeout=30)
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        raise RuntimeError(f"Swift ViewModel smoke timed out after {exc.timeout}s:\n{output}") from exc
    if run_result.returncode != 0:
        raise RuntimeError(f"Swift ViewModel smoke failed ({run_result.returncode}):\n{run_result.stdout}")
    print(run_result.stdout.strip())


def main(argv: list[str] | None = None) -> int:
    authorized_keys_before = _authorized_keys_stat()
    result = _run(argv)
    if _authorized_keys_stat() != authorized_keys_before:
        print("macOS ViewModel smoke changed the user's SSH authorized_keys", file=sys.stderr)
        return 1
    return result


def _run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke test macOS RemoteDashboardViewModel against the real Remote Agent.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--flow", choices=("all", "agent", "tailscale"), default="agent", help="tailscale covers late Tailscale readiness and takes about two minutes")
    parser.add_argument("--source-dir", type=Path, default=MACOS_SOURCE_DIR, help="Swift sources for --flow tailscale, e.g. an extracted baseline")
    parser.add_argument("--scenarios", default="", help="comma-separated names to run only part of --flow tailscale")
    args = parser.parse_args(argv)
    if args.flow != "agent":
        tailscale_result = _run_tailscale_flow(args.source_dir, args.scenarios)
        if tailscale_result or args.flow == "tailscale":
            return tailscale_result

    port = args.port or _free_loopback_port()
    base_url = f"http://{args.host}:{port}"
    production_cache_signature = _production_process_cache_signatures()

    with tempfile.TemporaryDirectory(prefix="hh-macos-viewmodel-smoke-") as temp_root:
        temp_dir = Path(temp_root).resolve()
        fake_tailscale = _write_fake_tailscale(temp_dir)
        smoke_home = temp_dir / "home"
        smoke_home.mkdir()
        env = os.environ.copy()
        env.update(
            {
                # Pairing registers an SSH key in the agent's ~/.ssh/authorized_keys.
                "HOME": str(smoke_home),
                "CFFIXED_USER_HOME": str(smoke_home),
                "HH_SMOKE_TAILSCALE": str(fake_tailscale),
                "HH_TEST_APPDATA_DIR": str(temp_dir / "host-appdata"),
                "HH_API_HOST": args.host,
                "HH_API_PORT": str(port),
                "HH_REMOTE_REQUIRE_AUTH": "0",
                "HH_REMOTE_CACHE_DIR": str(temp_dir / "remote-client-cache"),
                "HH_REMOTE_PREFS_SUITE": f"dev.homeworkhelper.remote.smoke.{os.getpid()}",
                "HH_REMOTE_NO_EXTERNAL_STATE": "1",
                "PYTHONPATH": str(PROJECT_ROOT),
            }
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import os, runpy; import src.core.tailscale as ts; "
                "ts._macos_tailscale_candidates = lambda: [(os.environ['HH_SMOKE_TAILSCALE'], 'smoke')]; "
                "ns = runpy.run_path('homework_helper.pyw'); ns['run_server_main']()",
            ],
            cwd=PROJECT_ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_for_status(base_url, timeout_seconds=args.timeout)
            seed_status, seed_body = _json_request(
                "POST",
                f"{base_url}/processes",
                body={
                    "id": "smoke-game",
                    "name": "Smoke Game",
                    "monitoring_path": "/bin/echo",
                    "launch_path": "/bin/echo",
                    "preferred_launch_type": "direct",
                },
            )
            if seed_status != 201:
                raise RuntimeError(f"process seed failed: {seed_status} {seed_body}")
            pair_status, pair_body = _json_request("POST", f"{base_url}/remote/pair/start")
            if pair_status != 200:
                raise RuntimeError(f"pair/start failed: {pair_status} {pair_body}")
            code = str(pair_body.get("code") or "")
            if len(code) != 6 or not code.isdigit():
                raise RuntimeError(f"unexpected pairing code payload: {pair_body}")
            fake_smartthings = temp_dir / "smartthings"
            fake_smartthings.write_text(
                """#!/bin/sh
if [ "$1" = "devices" ]; then
  cat <<'EOF'
───────────────────────────────────────────────────────────────────────────────────────────────
 #  Label                Name                     Type    Device Id
───────────────────────────────────────────────────────────────────────────────────────────────
 1  PC 켜기              vWOL.v1                  LAN     145ad447-9969-4ee7-bda0-1760430d9be1
 2  PC 플러그            Samjin Wi-Fi Smart Plug  MQTT    1693383e-f46b-4e90-ba3b-1d0aca9c27bf
───────────────────────────────────────────────────────────────────────────────────────────────
EOF
  exit 0
fi
exit 0
""",
                encoding="utf-8",
            )
            fake_smartthings.chmod(0o755)
            fake_moonlight = temp_dir / "moonlight"
            fake_moonlight.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_moonlight.chmod(0o755)
            fake_moonlight_prefs = temp_dir / "moonlight.plist"
            fake_moonlight_prefs.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>hosts.size</key>
  <integer>1</integer>
  <key>hosts.1.uuid</key>
  <string>smoke-moonlight-host</string>
  <key>hosts.1.hostname</key>
  <string>smoke-host</string>
  <key>hosts.1.localaddress</key>
  <string>127.0.0.1</string>
  <key>hosts.1.localport</key>
  <integer>__SMOKE_PORT__</integer>
  <key>hosts.1.apps.size</key>
  <integer>1</integer>
  <key>hosts.1.apps.1.name</key>
  <string>Desktop</string>
  <key>hosts.1.apps.1.id</key>
  <integer>0</integer>
  <key>hosts.1.apps.1.hidden</key>
  <false/>
</dict>
</plist>
""".replace("__SMOKE_PORT__", str(port)),
                encoding="utf-8",
            )
            smoke_ssh_key = temp_dir / "smoke_ssh" / "homeworkhelper_remote_ed25519"
            env["HH_REMOTE_MOONLIGHT_APP_PATHS"] = str(fake_moonlight)
            env["HH_REMOTE_MOONLIGHT_PREFS_PATH"] = str(fake_moonlight_prefs)
            env["HH_REMOTE_MOONLIGHT_IGNORE_RUNNING_APPS"] = "1"
            offline_base_url = f"http://127.0.0.1:{_free_loopback_port()}"
            _compile_and_run_swift_smoke(base_url, offline_base_url, code, str(fake_smartthings), str(smoke_ssh_key), temp_dir, env)
            _assert_production_cache_unchanged(production_cache_signature)
            return 0
        except Exception as exc:
            print(f"macOS RemoteDashboardViewModel smoke failed: {exc}", file=sys.stderr)
            try:
                _assert_production_cache_unchanged(production_cache_signature)
            except Exception as guard_exc:
                print(f"macOS RemoteDashboardViewModel smoke isolation guard failed: {guard_exc}", file=sys.stderr)
            with contextlib.suppress(Exception):
                process.terminate()
                output, _ = process.communicate(timeout=5)
                if output:
                    print("\n--- server output ---", file=sys.stderr)
                    print(output, file=sys.stderr)
            return 1
        finally:
            process.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=5)
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
