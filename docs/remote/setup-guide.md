# HomeworkHelper Remote Client Setup Guide

개발·진단·검증·배포 시작 경로는 [종합 작업 가이드](../WORK_GUIDE.md)를 따른다.

HomeworkHelper exposes a local **Remote Agent** from the Windows host app and controls it from the macOS menu-bar client. The current contract is host-owned data + token-protected remote endpoints + client-local power/Moonlight orchestration. Do not treat old roadmap, migration, spike, or preview-GUI notes as active remote requirements.

## 1. Remote Agent

Local development:

```bash
./.venv/bin/python homework_helper.pyw --server
```

Trusted private-network access:

```bash
HH_API_HOST=0.0.0.0 \
HH_API_PORT=8000 \
HH_REMOTE_REQUIRE_AUTH=1 \
./.venv/bin/python homework_helper.pyw --server
```

`--server` starts the FastAPI Remote Agent without entering the GUI single-instance/admin prompt path. SSH real-device test sessions can use `tools/ssh_host_testbench.py`; it shadow-copies the installed package, assigns an isolated port/mutex/AppData root, writes a local report under `artifacts/ssh-host-testbench/`, and cleans the remote temp root after the run.

Security rules:

- Never expose the Remote Agent without bearer-token auth.
- Prefer private LAN/tailnet routing or an explicitly authenticated reverse proxy over unauthenticated public forwarding.
- First-time VPN/system-extension/account approval remains an explicit user/admin action.
- `/remote/pair/start` is intended for loopback or trusted setup paths.
- The host does not expose arbitrary shell execution endpoints.
- If TCP is reachable but Remote Agent HTTP hangs or the Windows host app becomes sluggish, preserve the current state before restarting and follow `docs/remote/host-ssh-diagnostics-runbook.md`.
- For package-environment logic checks, prefer the isolated SSH testbench in `docs/remote/host-ssh-diagnostics-runbook.md` over probing or killing the production host process.

## 2. Pairing and token storage

1. Create a six-digit pairing code on the host:

```bash
curl -X POST http://127.0.0.1:8000/remote/pair/start
```

2. Enter Remote Agent URL, device name, and pairing code in the client.
3. Client calls `POST /remote/pair/confirm` and stores the returned device token.
4. Protected `/remote/*` endpoints use `Authorization: Bearer <token>`.
5. macOS keeps the returned device token stable until explicit device revoke via `/remote/devices*`.

Token storage requirements:

- macOS secret token: Keychain.
- Plain preferences: URL, device name, UI settings, cached non-secret host metadata only.
- Smoke tests must inject temporary token/preference/cache roots and must not mutate production user state.

## 3. Shared Remote API surface

Core endpoints:

- `GET /remote/status`, `GET /remote/capabilities`, `GET /remote/readiness`
- `GET /remote/processes`, `POST /remote/processes/{id}/launch`, `POST /remote/processes/{id}/stop`
- `GET /remote/shortcuts`, `POST /remote/shortcuts/{id}/open`
- `GET /remote/dashboard/summary`
- `GET /remote/beholder/incidents`
- `GET /remote/game-links`, `POST /remote/game-links`
- `GET /remote/mobile-sessions/active`
- `POST /remote/mobile-sessions/start`, `POST /remote/mobile-sessions/end`
- `GET /remote/devices`, `DELETE /remote/devices/{id}`, `DELETE /remote/devices/revoked`
- `GET /remote/logging/config`, `PUT /remote/logging/config`
- `GET /remote/power/status`, `GET /remote/power/setup`, `POST /remote/power/ssh-key`

Payload synchronization rules:

- Host data remains authoritative for process/game/link/session state.
- Client caches are disposable acceleration state, not a source of truth.
- Auth failures must return the client to a clearly repairable pairing/auth state.

## 4. macOS client UX and supervisor contract

Source: `clients/macos`

```bash
swift build --package-path clients/macos
```

Release packages are built on that Mac through `python build.py`. Read the
[build guide](../guides/build-guide.md) first; do not call the internal packaging
helper or manually assemble a deployment bundle.

Primary UX contract:

- The menu-bar popover is the normal control surface and uses the system background.
- 전체 화면에서 메뉴 막대가 숨겨져 있어도 전역 단축키 한 번으로 팝오버를 표시할 수 있어야 한다. 표시 요청 뒤 추가 입력이 없으면 표시 완료 후 키보드 포커스를 받아 `Esc`로 닫을 수 있어야 한다.
- 닫힌 요청이나 새 표시 요청으로 대체된 요청의 예약된 포커스 이동은 실행하지 않는다.
- 앱의 비활성화 자체를 팝오버 닫기 조건으로 사용하지 않는다. 일반 데스크톱에서도 `Cmd+Tab`으로 다른 앱으로 전환하는 것만으로는 닫히지 않을 수 있다.
- 다른 앱이나 앱 자신의 다른 창을 클릭하면 팝오버를 닫고, 팝오버 자체와 자식 창에서의 클릭은 그대로 전달한다. 상태 아이템 재클릭과 명시적인 설정 열기의 기존 닫기 경로를 유지한다.
- Settings opens only through explicit settings actions or the app shortcut.
- Pairing state, host reachability, Remote Agent auth, game/process state, and Moonlight desktop-session state must update the popover immediately enough for user decisions.
- Moonlight state is client-observed as well as app-command-observed; a visible Moonlight desktop session should be reflected even if it was launched externally.
- Moonlight 대상은 Base URL 하나를 기준으로 정한다. 주기 확인과 `Moonlight ON`은 같은 연결 확인에서 Tailscale 상태를 다시 읽은 뒤 대상을 정하므로 앱과 Tailscale의 시작 순서에 좌우되지 않는다. Tailscale 조회가 실패하거나 실행 중이 아니면 마지막으로 읽은 정보를 유지한다.
- `Moonlight OFF`는 설정된 호스트의 스트림을 하나로 확인한 뒤 해당 Mac 앱에 정상 종료를 요청한다. 앱이 종료됐고 다른 Moonlight 앱이 실행 중이지 않을 때 기존 호스트 종료 명령을 실행한다.

Supervisor state contract:

- Connection state distinguishes host unreachable, Remote Agent unavailable, auth rejected, paired/ready, and degraded evidence.
- Evidence layers include HTTP readiness, pairing/auth response, cached host metadata, and client-local reachability signals.
- Client resume should request an immediate probe rather than waiting for the next slow poll.
- Recovery with unchanged revision should not duplicate cached processes or sessions.

Power boundary:

- The host reports readiness and can register SSH public keys.
- Wake/sleep/restart/shutdown are client-local side effects.
- Clients without a direct local power adapter must keep power buttons disabled.
- An explicit matching OpenSSH response confirms command acceptance. See the [Windows power-control contract](../development/windows-host-lifecycle.md#전원-제어) for request and follow-up outcomes.

Connection-state scenarios that must remain covered by tests/smokes:

- External host shutdown / hibernate
- Tailscale reachable but HTTP server down
- Auth rejected
- Client wake command accepted
- Recovery with unchanged revision
- Mac sleep then resume

## 5. Verification

Remote route/static checks:

```bash
./.venv/bin/python -m pytest tests/test_remote_routes.py
./.venv/bin/python -m pytest tests/test_remote_macos_client_static.py
swift build --package-path clients/macos
./.venv/bin/python tools/smoke_macos_remote_viewmodel.py
# Tailscale 준비 순서나 Moonlight 대상 확인을 바꿨을 때(약 2분)
./.venv/bin/python tools/smoke_macos_remote_viewmodel.py --flow tailscale
```

Stateful client smoke isolation contract:

- Client smokes must isolate local persistence from production user state.
- macOS ViewModel smoke must set `HH_REMOTE_CACHE_DIR`, `HH_REMOTE_PREFS_SUITE`, injected token store, and temporary power paths.
- Smoke fixtures may not write to production cache paths such as `~/Library/Application Support/HomeworkHelperRemote/cache/processes.json`.
- Tests that intentionally verify cache behavior must assert the production cache signature is unchanged.
- `tools/smoke_macos_connection_supervisor.py` validates the macOS supervisor state reducer.
# 로그인 전 연결과 권한 서비스

로그인 전 PC·Apollo 연결과 로그인 후 HomeworkHelper 기능은 별도로 준비됩니다.
설치와 상태 표시, SSH 전원 제어의 소유 계약은
[Windows 호스트 수명주기 계약](../development/windows-host-lifecycle.md)을 참고하세요.
