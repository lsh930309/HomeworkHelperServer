# api_client.py

import requests
from dataclasses import dataclass
from typing import Any, List, Optional
import uuid
from src.api.runtime_config import local_api_request, resolve_local_api_base_url
from src.data import beholder
from src.data.data_models import ManagedProcess, WebShortcut, GlobalSettings, ProcessSession


class BeholderIncidentRequired(requests.HTTPError):
    """Raised when the backend blocks a DB mutation and creates an incident."""

    def __init__(self, response: requests.Response, incident: dict[str, Any]):
        self.incident = incident
        super().__init__(incident.get("safe_recommendation") or response.text, response=response)


class DatabaseMaintenanceResponse(requests.HTTPError):
    """A background request was rejected while DB maintenance drains traffic."""

    def __init__(self, response: requests.Response, retry_after_seconds: int = 2):
        self.retry_after_seconds = int(retry_after_seconds)
        super().__init__("database_maintenance", response=response)


class DatabaseFaultedResponse(requests.HTTPError):
    """DB access is intentionally disabled until a verified restore succeeds."""


@dataclass(frozen=True, slots=True)
class BackgroundHttpResult:
    status_code: int
    payload: Any
    elapsed_seconds: float


class BackgroundApiTransport:
    """Pure, cache-free HTTP transport intended for Qt worker threads.

    Every request goes through `local_api_request`.  This class never mutates
    GUI-owned model caches.
    """

    def __init__(self, base_url: str = "http://127.0.0.1:8000"):
        self.base_url = resolve_local_api_base_url(base_url)

    def request_json(
        self,
        method: str,
        path: str,
        *,
        timeout: float,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> BackgroundHttpResult:
        import time

        started_at = time.monotonic()
        response = local_api_request(
            method,
            f"{self.base_url}{path}",
            params=params,
            json=json_body,
            headers=headers,
            timeout=max(0.001, float(timeout)),
        )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        code = payload.get("code") if isinstance(payload, dict) else None
        if response.status_code == 503 and code == "database_maintenance":
            retry_after = payload.get("retry_after_seconds", 2)
            raise DatabaseMaintenanceResponse(response, int(retry_after or 2))
        if response.status_code == 503 and code == "database_faulted":
            raise DatabaseFaultedResponse("database_faulted", response=response)
        if response.status_code == 409 and isinstance(payload, dict):
            incident = payload.get("beholder_incident")
            if isinstance(incident, dict):
                raise BeholderIncidentRequired(response, incident)
        response.raise_for_status()
        return BackgroundHttpResult(
            status_code=response.status_code,
            payload=payload,
            elapsed_seconds=time.monotonic() - started_at,
        )

    def get_json(self, path: str, *, timeout: float = 10.0) -> BackgroundHttpResult:
        return self.request_json("GET", path, timeout=timeout)

    def post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float = 10.0,
        headers: dict[str, str] | None = None,
    ) -> BackgroundHttpResult:
        return self.request_json("POST", path, timeout=timeout, json_body=payload, headers=headers)

    def put_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float = 10.0,
        headers: dict[str, str] | None = None,
    ) -> BackgroundHttpResult:
        return self.request_json("PUT", path, timeout=timeout, json_body=payload, headers=headers)

    def delete_json(
        self,
        path: str,
        *,
        timeout: float = 10.0,
        headers: dict[str, str] | None = None,
    ) -> BackgroundHttpResult:
        return self.request_json("DELETE", path, timeout=timeout, headers=headers)

    def start_session(
        self,
        *,
        app_instance_id: str,
        process_id: str,
        process_name: str,
        pid: int,
        process_create_time: float,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        lease_token = (
            f"{app_instance_id}:{process_id}:{int(pid)}:{float(process_create_time):.6f}"
        )
        result = self.post_json(
            "/sessions",
            {
                "process_id": process_id,
                "process_name": process_name,
                "start_timestamp": float(process_create_time),
                "session_owner": "process_monitor",
                "lease_token": lease_token,
                "runtime_evidence": {
                    "current_process_running": True,
                    "app_instance_id": app_instance_id,
                    "pid": int(pid),
                    "process_create_time": float(process_create_time),
                },
            },
            timeout=timeout,
            headers={
                "X-HH-Beholder-Actor": "process_monitor",
                "X-HH-Beholder-Operation": "runtime_start",
            },
        )
        return result.payload if isinstance(result.payload, dict) else {}

    def patch_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float = 10.0,
        headers: dict[str, str] | None = None,
    ) -> BackgroundHttpResult:
        return self.request_json("PATCH", path, timeout=timeout, json_body=payload, headers=headers)

    def end_session(
        self,
        *,
        session_id: int,
        end_timestamp: float,
        stamina_at_end: int | None = None,
        resource_percent_at_end: float | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "end_timestamp": float(end_timestamp),
            "session_duration": 0,
            "close_reason": "process_exit",
        }
        if stamina_at_end is not None:
            payload["stamina_at_end"] = int(stamina_at_end)
        if resource_percent_at_end is not None:
            payload["resource_percent_at_end"] = float(resource_percent_at_end)
        result = self.put_json(
            f"/sessions/{int(session_id)}/end",
            payload,
            timeout=timeout,
            headers={
                "X-HH-Beholder-Actor": "process_monitor",
                "X-HH-Beholder-Operation": "runtime_stop",
            },
        )
        return result.payload if isinstance(result.payload, dict) else {}

    def update_process_stamina(
        self,
        process_id: str,
        stamina_current: int,
        stamina_max: int,
        stamina_updated_at: float,
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Persist stamina fields without touching an ``ApiClient`` cache."""
        result = self.patch_json(
            f"/processes/{process_id}/stamina",
            {
                "stamina_current": int(stamina_current),
                "stamina_max": int(stamina_max),
                "stamina_updated_at": float(stamina_updated_at),
            },
            timeout=timeout,
            headers={
                "X-HH-Beholder-Actor": "hoyolab_slow_followup",
                "X-HH-Beholder-Operation": "process_stamina_refresh",
            },
        )
        if not isinstance(result.payload, dict):
            raise ValueError("스태미나 저장 API가 저장된 프로세스를 반환하지 않았습니다.")
        return result.payload

    def update_process_resource(
        self,
        process_id: str,
        resource_percent: float | None,
        resource_updated_at: float | None,
        resource_status: str | None,
        resource_label: str | None = None,
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Persist external-resource fields without mutating GUI state."""
        result = self.patch_json(
            f"/processes/{process_id}/resource",
            {
                "resource_percent": resource_percent,
                "resource_updated_at": resource_updated_at,
                "resource_status": resource_status,
                "resource_label": resource_label,
            },
            timeout=timeout,
            headers={
                "X-HH-Beholder-Actor": "resource_tracker",
                "X-HH-Beholder-Operation": "process_resource_update",
            },
        )
        if not isinstance(result.payload, dict):
            raise ValueError("리소스 저장 API가 저장된 프로세스를 반환하지 않았습니다.")
        return result.payload

    def observe_process_resource(
        self,
        process_id: str,
        session_id: int | None = None,
        *,
        expected_target: tuple[str, ...] | None = None,
        timeout: float = 45.0,
    ) -> dict[str, Any]:
        """제공자 조회·저장을 API에 맡기며 호출자가 값이나 조회 시각을 제출하지 않는다."""
        body: dict[str, Any] = {"session_id": session_id}
        if expected_target is not None:
            body["expected_target"] = list(expected_target)
        result = self.post_json(
            f"/processes/{process_id}/resource-observation",
            body,
            timeout=timeout,
        )
        if not isinstance(result.payload, dict):
            raise ValueError("자원 관측 API가 관측 결과를 반환하지 않았습니다.")
        return result.payload

    def update_provider_credential_health(
        self,
        payload: dict[str, Any],
        *,
        timeout: float = 10.0,
    ) -> None:
        provider = str(payload["provider"])
        self.post_json(
            f"/provider-health/{provider}",
            dict(payload),
            timeout=timeout,
        )

    def run_due_daily_checkins(
        self,
        *,
        trigger: str,
        timeout: float = 65.0,
    ) -> dict[str, Any]:
        result = self.post_json(
            "/daily-checkin/run-due",
            {"trigger": str(trigger)},
            timeout=timeout,
        )
        return result.payload if isinstance(result.payload, dict) else {}


class ApiClient:
    """
    FastAPI 서버와 통신하여 데이터를 CRUD하는 클라이언트.
    GUI의 데이터 읽기·쓰기를 호스트 API/CRUD 경계로 전달합니다.
    """
    _DEFAULT_BASE_URL = "http://127.0.0.1:8000"

    def __init__(self, base_url: str = _DEFAULT_BASE_URL):
        # 패키지/스모크 환경에서 동적으로 선택된 포트를 한 곳에서 해석합니다.
        self.base_url = (
            resolve_local_api_base_url()
            if base_url == self._DEFAULT_BASE_URL
            else resolve_local_api_base_url(base_url)
        )
        self.app_instance_id = str(uuid.uuid4())
        self.latest_beholder_incident: dict[str, Any] | None = None
        self.last_connection_error: str | None = None
        self.connection_errors: list[str] = []
        self.initial_load_errors: list[str] = []
        self._pending_beholder_overrides: dict[tuple[str, str], str] = {}
        # 최초 실행 시, 서버에서 모든 데이터를 가져와 내부 변수에 저장합니다.
        self.managed_processes: List[ManagedProcess] = self._fetch_all_processes()
        self.web_shortcuts: List[WebShortcut] = self._fetch_all_web_shortcuts()
        self.global_settings: GlobalSettings = self._fetch_global_settings()
        self.initial_load_errors = list(self.connection_errors)


    def _raise_for_status(self, response: requests.Response) -> None:
        if response.status_code == 409:
            try:
                body = response.json()
            except ValueError:
                body = {}
            incident = body.get("beholder_incident")
            if incident:
                if incident.get("status") == "pending":
                    self.latest_beholder_incident = incident
                raise BeholderIncidentRequired(response, incident)
        response.raise_for_status()

    def _record_connection_error(self, context: str, error: Exception) -> None:
        message = f"{context}: {error}"
        self.last_connection_error = message
        self.connection_errors.append(message)

    def pop_latest_beholder_incident(self) -> dict[str, Any] | None:
        incident = self.latest_beholder_incident
        self.latest_beholder_incident = None
        return incident

    def _beholder_headers(self, actor: str, operation: str) -> dict[str, str]:
        headers = {"X-HH-Beholder-Actor": actor, "X-HH-Beholder-Operation": operation}
        token = self._pending_beholder_overrides.get((operation, actor))
        if token:
            headers["X-HH-Beholder-Override"] = token
        return headers

    def _clear_pending_override(self, actor: str, operation: str) -> None:
        self._pending_beholder_overrides.pop((operation, actor), None)

    def _remember_override_token(self, result: dict[str, Any] | None) -> None:
        if not result or not result.get("override_token"):
            return
        incident = result.get("incident") or {}
        operation = incident.get("operation_kind")
        actor = incident.get("actor")
        if operation and actor:
            self._pending_beholder_overrides[(operation, actor)] = result["override_token"]

    def get_active_beholder_incidents(self) -> list[dict[str, Any]]:
        try:
            response = local_api_request("GET", f"{self.base_url}/api/beholder/incidents/active", timeout=5)
            self._raise_for_status(response)
            return response.json().get("incidents", [])
        except requests.RequestException as e:
            print(f"Beholder incident 조회 실패: {e}")
            return []

    def resolve_beholder_incident(self, incident_id: int, action: str) -> dict[str, Any] | None:
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/api/beholder/incidents/{incident_id}/resolve",
                json={"action": action},
                timeout=10,
            )
            self._raise_for_status(response)
            result = response.json()
            self._remember_override_token(result)
            if result.get("action") == "close_sessions_and_delete_process":
                self.managed_processes = self._fetch_all_processes()
            return result
        except requests.RequestException as e:
            print(f"Beholder incident 결정 저장 실패: {e}")
            return None

    def send_runtime_heartbeat(self, *, shutdown: bool = False, runtime_kind: str = "pyside6") -> dict[str, Any] | None:
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/api/beholder/runtime/heartbeat",
                json={"app_instance_id": self.app_instance_id, "runtime_kind": runtime_kind, "shutdown": shutdown},
                timeout=5,
            )
            self._raise_for_status(response)
            return response.json()
        except requests.RequestException as e:
            print(f"런타임 heartbeat 저장 실패: {e}")
            return None

    def reconcile_open_sessions(self, running_process_ids: list[str]) -> list[dict[str, Any]]:
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/api/beholder/open-sessions/reconcile",
                json={"running_process_ids": running_process_ids},
                timeout=10,
            )
            self._raise_for_status(response)
            return response.json().get("incidents", [])
        except requests.RequestException as e:
            print(f"열린 세션 복구 점검 실패: {e}")
            return []


    def get_beholder_backups(self) -> list[dict[str, Any]]:
        try:
            response = local_api_request("GET", f"{self.base_url}/api/beholder/backups", timeout=5)
            self._raise_for_status(response)
            return response.json().get("backups", [])
        except requests.RequestException as e:
            print(f"Beholder 백업 목록 조회 실패: {e}")
            return []

    def restore_beholder_backup(self, slot: int) -> dict[str, Any] | None:
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/api/beholder/backups/restore",
                json={"slot": slot},
                timeout=20,
            )
            self._raise_for_status(response)
            result = response.json()
            self.managed_processes = self._fetch_all_processes()
            self.web_shortcuts = self._fetch_all_web_shortcuts()
            self.global_settings = self._fetch_global_settings()
            self._pending_beholder_overrides.clear()
            return result
        except requests.RequestException as e:
            print(f"Beholder 백업 복구 실패: {e}")
            return None

    def _fetch_all_processes(self) -> List[ManagedProcess]:
        """서버에서 모든 프로세스 목록을 가져옵니다."""
        try:
            response = local_api_request("GET", f"{self.base_url}/processes", timeout=10)
            self._raise_for_status(response)  # 200번대 상태 코드가 아니면 에러 발생
            processes_data = response.json()
            # JSON 딕셔너리 리스트를 ManagedProcess 객체 리스트로 변환
            return [ManagedProcess.from_dict(p) for p in processes_data]
        except requests.RequestException as e:
            self._record_connection_error("프로세스 목록 로드 실패", e)
            print(f"프로세스 목록을 불러오는 데 실패했습니다: {e}")
            return []

    # --- ManagedProcess 관련 메서드 ---

    def add_process(self, process: ManagedProcess) -> Optional[ManagedProcess]:
        """서버가 발급한 ID와 저장값을 가진 새 프로세스를 반환합니다."""
        try:
            # Pydantic 스키마에 맞게 id를 제외하고 데이터를 보냅니다.
            data_to_send = process.to_dict()
            if 'id' in data_to_send:
                del data_to_send['id']

            actor, operation = "process_editor", "process_create"
            response = local_api_request(
                "POST",
                f"{self.base_url}/processes",
                json=data_to_send,
                headers=self._beholder_headers(actor, operation),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override(actor, operation)
            created_process = ManagedProcess.from_dict(response.json())
            self.managed_processes.append(created_process)
            return created_process
        except requests.RequestException as e:
            print(f"프로세스 추가에 실패했습니다: {e}")
            return None

    def remove_process(self, process_id: str) -> bool:
        """ID로 프로세스를 서버에서 삭제합니다."""
        try:
            actor, operation = "process_editor", "process_delete"
            response = local_api_request(
                "DELETE",
                f"{self.base_url}/processes/{process_id}",
                headers=self._beholder_headers(actor, operation),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override(actor, operation)
            
            # 성공 시, 내부 데이터 목록도 새로고침합니다.
            self.managed_processes = self._fetch_all_processes()
            return True
        except requests.RequestException as e:
            print(f"프로세스 삭제에 실패했습니다: {e}")
            return False

    def update_process(self, updated_process: ManagedProcess) -> bool:
        """기존 프로세스 정보를 서버에서 업데이트합니다."""
        try:
            data_to_send = updated_process.to_dict()
            if 'id' in data_to_send:
                del data_to_send['id'] # id는 경로로 전달하므로 본문에서는 제외

            actor, operation = "process_editor", "process_update"
            response = local_api_request(
                "PUT",
                f"{self.base_url}/processes/{updated_process.id}",
                json=data_to_send,
                headers=self._beholder_headers(actor, operation),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override(actor, operation)
            
            # 성공 시, 내부 데이터 목록도 새로고침합니다.
            self.managed_processes = self._fetch_all_processes()
            return True
        except requests.RequestException as e:
            print(f"프로세스 업데이트에 실패했습니다: {e}")
            return False

    def update_wuwa_link(self, selected_resource_key: str | None) -> bool:
        """계정 선택과 해당 제공자의 게임 정규화를 한 API writer에 맡긴다."""
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/resource-providers/wuwa/link",
                json={"selected_resource_key": selected_resource_key}, timeout=10,
            )
            self._raise_for_status(response)
            self.managed_processes = self._fetch_all_processes()
            return True
        except requests.RequestException:
            print("명조 연결 설정 저장에 실패했습니다.")
            return False

    def migrate_wuwa_link(self) -> bool:
        """앱 초기화의 명시적 쓰기 단계에서만 구버전 계정 선택을 이동한다."""
        try:
            response = local_api_request("POST", f"{self.base_url}/resource-providers/wuwa/migrate-link", timeout=10)
            self._raise_for_status(response)
            self.managed_processes = self._fetch_all_processes()
            return True
        except requests.RequestException:
            print("기존 명조 연결 설정 이동에 실패했습니다.")
            return False

    def update_process_runtime_state(self, updated_process: ManagedProcess) -> bool:
        """Persist the monitor-owned last-played value, without cached resource fields."""
        actor, operation = "process_monitor", "process_runtime_state_update"
        payloads: list[dict[str, Any]] = []
        if updated_process.last_played_timestamp is not None:
            payloads.append({"last_played_timestamp": updated_process.last_played_timestamp})
        if not payloads:
            return True
        try:
            for payload in payloads:
                response = local_api_request(
                    "PATCH",
                    f"{self.base_url}/processes/{updated_process.id}/runtime-state",
                    json=payload,
                    headers=self._beholder_headers(actor, operation),
                    timeout=10,
                )
                self._raise_for_status(response)
            self._clear_pending_override(actor, operation)
            self.managed_processes = self._fetch_all_processes()
            return True
        except requests.RequestException as e:
            print(f"프로세스 런타임 상태 저장에 실패했습니다: {e}")
            return False

    def update_process_stamina(
        self,
        process_id: str,
        stamina_current: int,
        stamina_max: int,
        stamina_updated_at: float,
    ) -> bool:
        """Persist only HoYoLab stamina fields after slow follow-up reconciliation."""
        try:
            response = local_api_request(
                "PATCH",
                f"{self.base_url}/processes/{process_id}/stamina",
                json={
                    "stamina_current": stamina_current,
                    "stamina_max": stamina_max,
                    "stamina_updated_at": stamina_updated_at,
                },
                headers=self._beholder_headers("hoyolab_slow_followup", "process_stamina_refresh"),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override("hoyolab_slow_followup", "process_stamina_refresh")
            self.managed_processes = self._fetch_all_processes()
            return True
        except requests.RequestException as e:
            print(f"프로세스 스태미나 저장에 실패했습니다: {e}")
            return False

    def update_process_resource(
        self,
        process_id: str,
        resource_percent: float | None,
        resource_updated_at: float | None,
        resource_status: str | None,
        resource_label: str | None = None,
    ) -> bool:
        """Persist only generic external resource fields."""
        try:
            response = local_api_request(
                "PATCH",
                f"{self.base_url}/processes/{process_id}/resource",
                json={
                    "resource_percent": resource_percent,
                    "resource_updated_at": resource_updated_at,
                    "resource_status": resource_status,
                    "resource_label": resource_label,
                },
                headers=self._beholder_headers("resource_tracker", "process_resource_update"),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override("resource_tracker", "process_resource_update")
            self.managed_processes = self._fetch_all_processes()
            return True
        except requests.RequestException as e:
            print(f"프로세스 리소스 저장에 실패했습니다: {e}")
            return False

    def get_provider_credential_health(self, provider: str | None = None) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Return the last observed cookie/token health for one provider or all providers."""
        try:
            url = f"{self.base_url}/provider-health"
            if provider:
                url = f"{url}/{provider}"
            response = local_api_request("GET", url, timeout=10)
            if response.status_code == 404 and provider:
                return None
            self._raise_for_status(response)
            return response.json()
        except requests.RequestException as e:
            print(f"provider 인증 상태 조회 실패: {e}")
            return None

    def update_provider_credential_health(
        self,
        provider: str,
        status: str,
        *,
        reason: str | None = None,
        message: str | None = None,
        source: str | None = None,
        process_id: str | None = None,
        game_id: str | None = None,
        detected_at: float | None = None,
    ) -> dict[str, Any] | None:
        """Persist the last observed cookie/token health for a provider."""
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/provider-health/{provider}",
                json={
                    "provider": provider,
                    "status": status,
                    "reason": reason,
                    "message": message,
                    "source": source,
                    "process_id": process_id,
                    "game_id": game_id,
                    "detected_at": detected_at,
                },
                timeout=10,
            )
            self._raise_for_status(response)
            return response.json()
        except requests.RequestException as e:
            print(f"provider 인증 상태 저장 실패: {e}")
            return None

    def get_gacha_history(self, *, game: str, server: str, uid: str) -> dict[str, Any] | None:
        """저장된 계정별 기록을 읽는다. 조회 실패는 빈 이력과 구별한다."""
        try:
            response = local_api_request(
                "GET",
                f"{self.base_url}/api/gacha-history",
                params={"game": game, "server": server, "uid": uid},
                timeout=10,
            )
            self._raise_for_status(response)
            return response.json()
        except requests.RequestException:
            # 요청 예외에는 계정이 담긴 URL이 포함될 수 있다.
            return None

    def save_gacha_history(
        self, *, game: str, server: str, uid: str, data: dict[str, Any],
    ) -> dict[str, int] | None:
        """판독 및 저장을 호스트에 맡기고 신규 건수를 돌려받는다."""
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/api/gacha-history",
                json={"game": game, "server": server, "uid": uid, "data": data},
                timeout=10,
            )
            self._raise_for_status(response)
            return response.json()
        except requests.RequestException:
            return None

    def get_daily_checkin_games(self) -> list[dict[str, Any]]:
        """Return registered games that support API-first daily check-in."""
        try:
            response = local_api_request("GET", f"{self.base_url}/daily-checkin/games", timeout=10)
            self._raise_for_status(response)
            payload = response.json()
            return payload if isinstance(payload, list) else []
        except requests.RequestException as e:
            print(f"자동 출석 대상 조회 실패: {e}")
            return []

    def set_daily_checkin_enabled(self, process_id: str, enabled: bool, game_id: str | None = None) -> dict[str, Any] | None:
        """Persist per-registered-game check-in opt-in state."""
        try:
            response = local_api_request(
                "PATCH",
                f"{self.base_url}/daily-checkin/settings/{process_id}",
                json={"enabled": enabled, "game_id": game_id},
                timeout=10,
            )
            self._raise_for_status(response)
            return response.json()
        except requests.RequestException as e:
            print(f"자동 출석 설정 저장 실패: {e}")
            return None

    def get_daily_checkin_logs(
        self,
        *,
        process_id: str | None = None,
        game_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return recent daily check-in attempt logs."""
        params: dict[str, Any] = {"limit": limit}
        if process_id:
            params["process_id"] = process_id
        if game_id:
            params["game_id"] = game_id
        try:
            response = local_api_request("GET", f"{self.base_url}/daily-checkin/logs", params=params, timeout=10)
            self._raise_for_status(response)
            payload = response.json()
            return payload if isinstance(payload, list) else []
        except requests.RequestException as e:
            print(f"자동 출석 로그 조회 실패: {e}")
            return []

    def run_daily_checkin(
        self,
        process_id: str,
        *,
        game_id: str | None = None,
        trigger: str = "manual_run",
    ) -> dict[str, Any] | None:
        """Run a single registered game's check-in immediately."""
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/daily-checkin/run",
                json={"process_id": process_id, "game_id": game_id, "trigger": trigger},
                timeout=35,
            )
            self._raise_for_status(response)
            return response.json()
        except requests.RequestException as e:
            print(f"자동 출석 실행 실패: {e}")
            return None

    def probe_daily_checkin_status(
        self,
        process_id: str,
        *,
        game_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Read a single registered game's check-in status without claiming."""
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/daily-checkin/status",
                json={"process_id": process_id, "game_id": game_id},
                timeout=35,
            )
            self._raise_for_status(response)
            return response.json()
        except requests.RequestException as e:
            print(f"자동 출석 상태 조회 실패: {e}")
            return None

    def run_due_daily_checkins(self, *, trigger: str = "periodic") -> dict[str, Any] | None:
        """Ask the local API process to execute all due opt-in check-ins."""
        try:
            response = local_api_request(
                "POST",
                f"{self.base_url}/daily-checkin/run-due",
                json={"trigger": trigger},
                timeout=65,
            )
            self._raise_for_status(response)
            payload = response.json()
            return payload if isinstance(payload, dict) else None
        except requests.RequestException as e:
            print(f"자동 출석 due 실행 실패: {e}")
            return None

    def get_process_by_id(self, process_id: str) -> Optional[ManagedProcess]:
        """ID로 단일 프로세스를 찾습니다 (내부 메모리에서)."""
        for p in self.managed_processes:
            if p.id == process_id:
                return p
        return None
    # --- WebShortcut 관련 메서드 ---

    def _fetch_all_web_shortcuts(self) -> List[WebShortcut]:
        """서버에서 모든 웹 바로 가기 목록을 가져옵니다."""
        try:
            response = local_api_request("GET", f"{self.base_url}/shortcuts", timeout=10)
            self._raise_for_status(response)
            shortcuts_data = response.json()
            return [WebShortcut.from_dict(sc) for sc in shortcuts_data]
        except requests.RequestException as e:
            self._record_connection_error("웹 바로가기 목록 로드 실패", e)
            print(f"웹 바로 가기 목록을 불러오는 데 실패했습니다: {e}")
            return []

    def add_web_shortcut(self, shortcut: WebShortcut) -> bool:
        """새로운 웹 바로 가기를 서버에 추가합니다."""
        try:
            data_to_send = shortcut.to_dict()
            if 'id' in data_to_send:
                del data_to_send['id']

            actor, operation = "web_shortcut_editor", "shortcut_create"
            response = local_api_request(
                "POST",
                f"{self.base_url}/shortcuts",
                json=data_to_send,
                headers=self._beholder_headers(actor, operation),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override(actor, operation)
            
            # 성공 시, 내부 데이터 목록도 새로고침합니다.
            self.web_shortcuts = self._fetch_all_web_shortcuts()
            return True
        except requests.RequestException as e:
            print(f"웹 바로 가기 추가에 실패했습니다: {e}")
            return False

    def remove_web_shortcut(self, shortcut_id: str) -> bool:
        """ID로 웹 바로 가기를 서버에서 삭제합니다."""
        try:
            actor, operation = "web_shortcut_editor", "shortcut_delete"
            response = local_api_request(
                "DELETE",
                f"{self.base_url}/shortcuts/{shortcut_id}",
                headers=self._beholder_headers(actor, operation),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override(actor, operation)
            
            # 성공 시, 내부 데이터 목록도 새로고침합니다.
            self.web_shortcuts = self._fetch_all_web_shortcuts()
            return True
        except requests.RequestException as e:
            print(f"웹 바로 가기 삭제에 실패했습니다: {e}")
            return False
        
    def update_web_shortcut(self, updated_shortcut: WebShortcut) -> bool:
        """기존 웹 바로 가기 정보를 서버에서 업데이트합니다."""
        try:
            data_to_send = updated_shortcut.to_dict()
            if 'id' in data_to_send:
                del data_to_send['id']

            actor, operation = "web_shortcut_editor", "shortcut_update"
            response = local_api_request(
                "PUT",
                f"{self.base_url}/shortcuts/{updated_shortcut.id}",
                json=data_to_send,
                headers=self._beholder_headers(actor, operation),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override(actor, operation)
            
            # 성공 시, 내부 데이터 목록도 새로고침합니다.
            self.web_shortcuts = self._fetch_all_web_shortcuts()
            return True
        except requests.RequestException as e:
            print(f"웹 바로 가기 업데이트에 실패했습니다: {e}")
            return False

    def mark_web_shortcut_opened(self, shortcut_id: str) -> bool:
        """웹 바로가기 클릭 완료 시각을 런타임 경로로 저장합니다."""
        try:
            actor, operation = "web_shortcut_runtime", "shortcut_opened"
            response = local_api_request(
                "POST",
                f"{self.base_url}/shortcuts/{shortcut_id}/opened",
                headers=self._beholder_headers(actor, operation),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override(actor, operation)

            self.web_shortcuts = self._fetch_all_web_shortcuts()
            return True
        except requests.RequestException as e:
            print(f"웹 바로 가기 완료 시각 저장에 실패했습니다: {e}")
            return False

    def get_web_shortcut_by_id(self, shortcut_id: str) -> Optional[WebShortcut]:
        """ID로 단일 웹 바로 가기를 찾습니다 (내부 메모리에서)."""
        for sc in self.web_shortcuts:
            if sc.id == shortcut_id:
                return sc
        return None
    # --- GlobalSettings 관련 메서드 ---

    def _fetch_global_settings(self) -> GlobalSettings:
        """서버에서 전역 설정을 가져옵니다."""
        try:
            response = local_api_request("GET", f"{self.base_url}/settings", timeout=10)
            self._raise_for_status(response)
            return GlobalSettings.from_dict(response.json())
        except requests.RequestException as e:
            self._record_connection_error("전역 설정 로드 실패", e)
            print(f"전역 설정을 불러오는 데 실패했습니다: {e}")
            return GlobalSettings()
        
    def save_global_settings(self, updated_settings: GlobalSettings, actor: str = "settings_full_update") -> bool:
        """전역 설정을 서버에 업데이트합니다."""
        try:
            payload = updated_settings.to_dict()
            # 수집 계정은 로컬 전용 경로에서만 변경한다.
            payload.pop("gacha_history_targets", None)
            method = "PUT"
            if actor in {"sidebar_settings_dialog", "global_settings_dialog", "remote_settings_dialog", "media_bgm_toggle"}:
                owned_fields = beholder.allowed_settings_fields_for_actor(actor)
                payload = {key: value for key, value in payload.items() if key in owned_fields}
                method = "PATCH"
            response = local_api_request(
                method,
                f"{self.base_url}/settings",
                json=payload,
                headers=self._beholder_headers(actor, "settings_update"),
                timeout=10,
            )
            self._raise_for_status(response)

            # 서버로부터 최종적으로 저장된 데이터를 응답으로 받습니다.
            saved_settings_data = response.json()

            # 서버가 보내준 최신 데이터로 내부 상태를 갱신합니다.
            self.global_settings = GlobalSettings.from_dict(saved_settings_data)

            return True
        except requests.RequestException as e:
            print(f"전역 설정 업데이트에 실패했습니다: {e}")
            return False # 실패 시 False 반환

    # --- ProcessSession 관련 메서드 ---

    def start_session(
        self,
        process_id: str,
        process_name: str,
        start_timestamp: float,
        *,
        pid: int | None = None,
        process_create_time: float | None = None,
    ) -> Optional[ProcessSession]:
        """새로운 프로세스 세션 시작"""
        try:
            create_time = float(process_create_time if process_create_time is not None else start_timestamp)
            stable_pid = int(pid or 0)
            data = {
                "process_id": process_id,
                "process_name": process_name,
                "start_timestamp": start_timestamp,
                "session_owner": "process_monitor",
                "lease_token": f"{self.app_instance_id}:{process_id}:{stable_pid}:{create_time:.6f}",
                "runtime_evidence": {
                    "current_process_running": True,
                    "app_instance_id": self.app_instance_id,
                    "pid": stable_pid,
                    "process_create_time": create_time,
                },
            }
            response = local_api_request(
                "POST",
                f"{self.base_url}/sessions",
                json=data,
                headers=self._beholder_headers("process_monitor", "runtime_start"),
                timeout=10,
            )
            self._raise_for_status(response)
            self._clear_pending_override("process_monitor", "runtime_start")
            return ProcessSession.from_dict(response.json())
        except requests.RequestException as e:
            print(f"세션 시작 실패: {e}")
            return None

    def end_session(
        self,
        session_id: int,
        end_timestamp: float,
        stamina_at_end: Optional[int] = None,
        resource_percent_at_end: Optional[float] = None,
    ) -> Optional[ProcessSession]:
        """프로세스 세션 종료"""
        try:
            data = {
                "end_timestamp": end_timestamp,
                "session_duration": 0  # 서버에서 자동 계산됨
            }
            if stamina_at_end is not None:
                data["stamina_at_end"] = stamina_at_end
            if resource_percent_at_end is not None:
                data["resource_percent_at_end"] = resource_percent_at_end
            response = local_api_request(
                "PUT",
                f"{self.base_url}/sessions/{session_id}/end",
                json=data,
                headers=self._beholder_headers("process_monitor", "runtime_stop"),
                timeout=10
            )
            self._raise_for_status(response)
            self._clear_pending_override("process_monitor", "runtime_stop")
            return ProcessSession.from_dict(response.json())
        except requests.RequestException as e:
            print(f"세션 종료 실패: {e}")
            return None

    def get_active_session(self, process_id: str) -> Optional[ProcessSession]:
        """특정 프로세스의 현재 활성 세션 조회"""
        try:
            response = local_api_request("GET", f"{self.base_url}/sessions/process/{process_id}/active", timeout=10)
            self._raise_for_status(response)
            data = response.json()
            return ProcessSession.from_dict(data) if data else None
        except requests.RequestException as e:
            print(f"활성 세션 조회 실패: {e}")
            return None

    def get_sessions_by_process(self, process_id: str, skip: int = 0, limit: int = 100) -> List[ProcessSession]:
        """특정 프로세스의 세션 이력 조회"""
        try:
            response = local_api_request(
                "GET",
                f"{self.base_url}/sessions/process/{process_id}",
                params={"skip": skip, "limit": limit},
                timeout=10
            )
            self._raise_for_status(response)
            sessions_data = response.json()
            return [ProcessSession.from_dict(s) for s in sessions_data]
        except requests.RequestException as e:
            print(f"세션 이력 조회 실패: {e}")
            return []

    def get_all_sessions(self, skip: int = 0, limit: int = 100) -> List[ProcessSession]:
        """모든 세션 조회"""
        try:
            response = local_api_request(
                "GET",
                f"{self.base_url}/sessions",
                params={"skip": skip, "limit": limit},
                timeout=10
            )
            self._raise_for_status(response)
            sessions_data = response.json()
            return [ProcessSession.from_dict(s) for s in sessions_data]
        except requests.RequestException as e:
            print(f"전체 세션 조회 실패: {e}")
            return []

    def get_last_session(self, process_id: str) -> Optional[ProcessSession]:
        """특정 프로세스의 가장 최근 완료된 세션 조회"""
        try:
            response = local_api_request("GET", f"{self.base_url}/sessions/process/{process_id}/last", timeout=10)
            if response.status_code == 404:
                return None
            self._raise_for_status(response)
            return ProcessSession.from_dict(response.json())
        except requests.RequestException as e:
            print(f"마지막 세션 조회 실패: {e}")
            return None
