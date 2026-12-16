"""Beholder incident API shared by the PySide6 GUI and internal runtime checks."""

from __future__ import annotations

import logging
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.data import beholder, crud, database, models, schemas
from src.data.database import Base, SessionLocal, auto_migrate_database, base_dir, data_dir, db_path, engine
from src.data.database_coordination import (
    DatabaseAccessUnavailable,
    DatabaseDrainTimeout,
    DatabaseFaultStatePersistenceError,
    create_database_coordinator,
    database_access_error_response,
    database_drain_timeout_response,
)

router = APIRouter(prefix="/api/beholder", tags=["beholder"])
logger = logging.getLogger(__name__)
_lifecycle_failure_lock = threading.Lock()


database_coordinator = create_database_coordinator(data_dir)


def database_access_gate(route_name: str = "legacy_database_request"):
    """Compatibility entry point returning a concurrent ownerless DB lease."""

    return database_coordinator.acquire_request(route_name)


def _require_valid_sqlite_backup(path: str | Path, *, gacha: bool = False) -> None:
    try:
        if gacha:
            database.validate_gacha_database(path)
        else:
            database.validate_host_database(path)
    except sqlite3.Error as exc:
        raise HTTPException(status_code=422, detail="백업의 DB 종류 또는 무결성을 확인할 수 없습니다.") from exc


def _copy_sqlite_database(source: str | Path, target: str | Path) -> None:
    src = sqlite3.connect(f"file:{Path(source)}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _copy_raw_database(source: str | Path, target: str | Path) -> None:
    """Preserve faulted DB bytes and existing sidecars without opening SQLite."""

    for suffix in ("", "-wal", "-shm"):
        source_file = Path(str(source) + suffix)
        if not source_file.exists():
            continue
        with source_file.open("rb") as original, Path(str(target) + suffix).open("wb") as snapshot:
            shutil.copyfileobj(original, snapshot)
            snapshot.flush()
            os.fsync(snapshot.fileno())


def _replace_raw_database(source: str | Path, target: str | Path) -> None:
    """Restore a preserved faulted original; it does not imply DB validity."""

    _remove_database_sidecars(target)
    os.replace(source, target)
    for suffix in ("-wal", "-shm"):
        source_file = str(source) + suffix
        if os.path.exists(source_file):
            os.replace(source_file, str(target) + suffix)


def _checkpoint_live_database(path: str | Path) -> None:
    if not os.path.exists(path):
        return
    conn = None
    try:
        conn = sqlite3.connect(path, timeout=0.25)
        conn.execute("PRAGMA busy_timeout=250")
        result = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if result is None or len(result) < 3:
            raise HTTPException(
                status_code=500,
                detail="현재 DB WAL checkpoint 결과를 확인할 수 없어 복구를 중단했습니다.",
            )
        busy, _wal_pages, _checkpointed_pages = result
        if int(busy) != 0:
            raise HTTPException(
                status_code=500,
                detail="현재 DB를 읽는 미조정 연결이 남아 있어 복구를 중단했습니다.",
            )
    except HTTPException:
        raise
    except sqlite3.Error as exc:
        raise HTTPException(status_code=500, detail=f"현재 DB WAL 정리에 실패해 복구를 중단했습니다: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()


def _remove_database_sidecars(path: str | Path) -> None:
    for suffix in ("-wal", "-shm"):
        sidecar = str(path) + suffix
        if os.path.exists(sidecar):
            os.remove(sidecar)


def _cleanup_temporary_database(path: str | Path) -> None:
    for candidate in (str(path), str(path) + "-wal", str(path) + "-shm"):
        if os.path.exists(candidate):
            os.remove(candidate)


def _strict_prepare_live_database() -> None:
    engine.dispose()
    Base.metadata.create_all(bind=engine)
    auto_migrate_database(strict=True)
    _require_valid_sqlite_backup(db_path)


BACKUP_SUMMARY_TABLES = {
    "managed_processes": "게임",
    "web_shortcuts": "웹 바로가기",
    "process_sessions": "플레이 기록",
    "gacha_history": "가챠 기록",
    "global_settings": "설정",
    "beholder_incidents": "비홀더 사건",
}


def get_db():
    lease = database_coordinator.acquire_request("beholder")
    db = None
    try:
        db = SessionLocal()
        yield db
    finally:
        try:
            if db is not None:
                db.close()
        finally:
            lease.release()


class ResolveRequest(BaseModel):
    action: str


class RuntimeHeartbeatRequest(BaseModel):
    app_instance_id: str
    runtime_kind: str = "pyside6"
    shutdown: bool = False


class LifecycleFailureRequest(BaseModel):
    kind: str
    process_id: str
    process_name: str
    runtime_token: str
    attempts: int
    error_type: str


class OpenSessionReconcileRequest(BaseModel):
    running_process_ids: list[str] = []


@router.get("/incidents/active")
def get_active_incidents(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"incidents": [beholder.incident_to_dict(i) for i in beholder.active_incidents(db)]}


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    incident = db.query(models.BeholderIncident).filter(models.BeholderIncident.id == incident_id).first()
    if incident is None:
        raise HTTPException(status_code=404, detail="Beholder incident를 찾을 수 없습니다.")
    return beholder.incident_to_dict(incident)


@router.post("/incidents/{incident_id}/resolve")
def resolve_incident(incident_id: int, payload: ResolveRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    incident = db.query(models.BeholderIncident).filter(models.BeholderIncident.id == incident_id).first()
    if incident is None:
        raise HTTPException(status_code=404, detail="Beholder incident를 찾을 수 없습니다.")

    try:
        return beholder.resolve_incident_action(db, incident, payload.action)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/runtime/heartbeat")
def update_runtime_heartbeat(payload: RuntimeHeartbeatRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    row = crud.upsert_app_runtime_heartbeat(
        db,
        app_instance_id=payload.app_instance_id,
        runtime_kind=payload.runtime_kind,
        shutdown=payload.shutdown,
    )
    return {
        "ok": True,
        "app_instance_id": row.app_instance_id,
        "runtime_kind": row.runtime_kind,
        "boot_id": row.boot_id,
        "started_at": row.started_at,
        "last_heartbeat_at": row.last_heartbeat_at,
        "last_shutdown_at": row.last_shutdown_at,
    }


def _record_lifecycle_failure_incident(
    db: Session,
    *,
    kind: str,
    process_id: str,
    process_name: str,
    runtime_token: str,
    attempts: int,
    error_type: str,
) -> models.BeholderIncident:
    """Return the one incident associated with a stable lifecycle event."""

    target = f"process_id={process_id};kind={kind};token={runtime_token}"
    existing = (
        db.query(models.BeholderIncident)
        .filter(
            models.BeholderIncident.operation_kind == "runtime_lifecycle_persistence_failure",
            models.BeholderIncident.target_summary == target,
        )
        .order_by(models.BeholderIncident.id.desc())
        .first()
    )
    if existing is None:
        operation = beholder.BeholderOperation(
            kind="runtime_lifecycle_persistence_failure",
            actor="process_monitor",
            evidence={"process_id": process_id, "kind": kind},
        )
        existing = beholder.create_incident(
            db,
            severity=beholder.SEVERITY_WARNING,
            operation=operation,
            target_summary=target,
            suspected_cause=(
                f"게임 {kind} 기록을 {max(0, attempts)}회 시도했으나 "
                f"완료를 확인하지 못했습니다 ({error_type[:80]})."
            ),
            current_state_summary="OS 실행 상태 표시는 즉시 반영됐지만 DB lifecycle 확정은 보류됐습니다.",
            proposed_change_summary="다음 앱 시작 시 open-session reconcile로 실제 실행 상태를 다시 확인합니다.",
            risk_score=55,
            risk_factors=["runtime_state_ambiguous"],
            safe_recommendation="앱과 API 연결을 확인한 뒤 재시작하여 lifecycle reconcile을 수행하세요.",
            user_title=f"{process_name} 실행 기록을 확정하지 못했습니다",
            user_summary="게임 실행 표시는 유지되지만 플레이 기록 저장 여부를 다시 확인해야 합니다.",
            user_impact="동일 token의 실패 사건은 한 건만 표시하며 별도 재생 상태는 저장하지 않습니다.",
            recommended_action="quarantine",
            available_actions=[
                {
                    "id": "quarantine",
                    "label": "재시작 후 재확인",
                    "description": "현재 상태를 보존하고 다음 startup reconcile에서 확인합니다.",
                    "recommended": True,
                },
                {
                    "id": "deny",
                    "label": "확인 완료",
                    "description": "진단만 확인하고 사건을 닫습니다.",
                },
            ],
        )
    return existing


@router.post("/runtime/lifecycle-failure")
def record_lifecycle_failure(
    payload: LifecycleFailureRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Persist an exhausted GUI lifecycle retry as a user-visible incident."""

    with _lifecycle_failure_lock:
        existing = _record_lifecycle_failure_incident(
            db,
            kind=payload.kind,
            process_id=payload.process_id,
            process_name=payload.process_name,
            runtime_token=payload.runtime_token,
            attempts=payload.attempts,
            error_type=payload.error_type,
        )
    return {"ok": True, "incident": beholder.incident_to_dict(existing)}


@router.post("/open-sessions/reconcile")
def reconcile_open_sessions(payload: OpenSessionReconcileRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    incidents = beholder.create_open_session_recovery_incidents(
        db,
        running_process_ids=set(payload.running_process_ids),
    )
    return {"incidents": [beholder.incident_to_dict(i) for i in incidents]}


def _db_summary(path: str | Path) -> dict[str, Any]:
    db_file = Path(path)
    exists = db_file.exists()
    summary: dict[str, Any] = {
        "path": str(db_file),
        "exists": exists,
        "size": db_file.stat().st_size if exists else 0,
        "modified_at": db_file.stat().st_mtime if exists else None,
        "table_counts": {},
        "integrity": "missing" if not exists else "unknown",
        "user_summary": "DB 파일이 없습니다." if not exists else "백업 내용을 확인 중입니다.",
    }
    if not exists:
        return summary

    try:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            summary["integrity"] = integrity[0] if integrity else "unknown"
            existing_tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            for table in BACKUP_SUMMARY_TABLES:
                if table in existing_tables:
                    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    summary["table_counts"][table] = int(count)
        finally:
            conn.close()
        counts = summary["table_counts"]
        game_count = counts.get("managed_processes", 0)
        session_count = counts.get("process_sessions", 0)
        shortcut_count = counts.get("web_shortcuts", 0)
        if set(counts) == {"gacha_history"}:
            summary["user_summary"] = f"가챠 기록 {counts['gacha_history']:,}건이 들어 있습니다."
        else:
            summary["user_summary"] = (
                f"게임 {game_count}개, 웹 바로가기 {shortcut_count}개, 플레이 기록 {session_count}건이 들어 있습니다."
            )
    except Exception as exc:
        summary["integrity"] = "unreadable"
        summary["error"] = str(exc)
        summary["user_summary"] = "백업 DB를 읽어 요약할 수 없습니다. 파일 손상 또는 잠금 가능성이 있습니다."
    return summary


BackupTarget = Literal["host", "gacha"]


def _backup_files(target: BackupTarget, slot: int | None = None) -> list[dict[str, Any]]:
    backup_dir = Path(base_dir) / "backups"
    prefix = "gacha_history" if target == "gacha" else "app_data"
    files = []
    for i in range(1, 4):
        if slot is not None and i != slot:
            continue
        path = backup_dir / f"{prefix}.backup.{i}.db"
        if path.exists():
            stat = path.stat()
            summary = _db_summary(path)
            files.append({
                "target": target,
                "slot": i,
                "path": str(path),
                "modified_at": stat.st_mtime,
                "size": stat.st_size,
                "summary": summary,
                "user_summary": summary["user_summary"],
                "integrity": summary["integrity"],
            })
    return files


def _fault_target() -> BackupTarget | None:
    snapshot = database_coordinator.snapshot()
    if snapshot.mode == "faulted":
        return "gacha" if (snapshot.fault_code or "").startswith("gacha_") else "host"
    return None


def _acquire_backup_read_lease(route_name: str):
    """Coordinate live-DB summaries with normal restore and fault recovery.

    Faulted mode exposes only this explicit recovery read admission.  Both
    lease types share the same active counter, so a restore cannot enter its
    replace section until every summary connection has closed.
    """

    if database_coordinator.snapshot().mode == "faulted":
        return database_coordinator.acquire_fault_recovery_read(route_name)
    return database_coordinator.acquire_request(route_name)


@router.get("/backups")
def list_backups() -> Any:
    try:
        lease = _acquire_backup_read_lease("GET /api/beholder/backups")
    except DatabaseAccessUnavailable as exc:
        return database_access_error_response(exc)
    with lease:
        fault_target = _fault_target()
        return {
            "backups": _backup_files("host") if fault_target != "gacha" else [],
            "gacha_backups": _backup_files("gacha") if fault_target != "host" else [],
            "current_db_path": db_path,
            "current": _db_summary(db_path),
            "gacha_current": _db_summary(database.gacha_db_path),
        }


class RestoreRequest(BaseModel):
    slot: int
    target: BackupTarget = "host"

    @property
    def live_path(self) -> str:
        return database.gacha_db_path if self.target == "gacha" else db_path

    def selected_backup(self) -> dict[str, Any]:
        if _fault_target() not in (None, self.target):
            raise HTTPException(status_code=409, detail="보호 상태인 DB의 백업만 복구할 수 있습니다.")
        files = _backup_files(self.target, self.slot)
        if not files:
            raise HTTPException(status_code=404, detail="선택한 백업을 찾을 수 없습니다.")
        _require_valid_sqlite_backup(files[0]["path"], gacha=self.target == "gacha")
        return files[0]


@router.post("/backups/restore-preview")
def restore_preview(payload: RestoreRequest) -> Any:
    try:
        lease = _acquire_backup_read_lease("POST /api/beholder/backups/restore-preview")
    except DatabaseAccessUnavailable as exc:
        return database_access_error_response(exc)
    with lease:
        backup = payload.selected_backup()
        current = _db_summary(payload.live_path)
        if payload.target == "gacha":
            old_count = current["table_counts"].get("gacha_history")
            old = f"현재 {old_count:,}건" if old_count is not None else "현재 건수 확인 불가"
            new_count = backup["summary"]["table_counts"]["gacha_history"]
            message = (
                f"모든 게임의 가챠 기록을 백업 {payload.slot}로 교체합니다. "
                f"({old} → {new_count:,}건)\n호스트 설정과 플레이 기록은 유지됩니다."
            )
        else:
            message = (
                f"호스트 설정과 플레이 기록을 백업 {payload.slot}로 교체합니다. "
                "수집 대상은 백업 시점으로 돌아가며 별도 가챠 기록은 유지됩니다."
            )
        if current["exists"]:
            message += "\n교체 전 원본은 별도 사본(snapshot)으로 보존됩니다."
        return {
            "backup": backup,
            "current": current,
            "impact": {
                "will_replace_current_db": True,
                "previous_snapshot_will_be_created": current["exists"],
                "summary": message,
            },
        }


def _prepare_restore_runtime() -> bool:
    """Require the owning GUI's completed drain; server-only has no GUI writers."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return True
    import json
    import psutil
    try:
        metadata = json.loads(Path(data_dir, "db_server_meta.json").read_text(encoding="utf-8"))
        process = psutil.Process(parent.pid)
        if (metadata.get("parent_pid") != parent.pid or
                abs(process.create_time() - float(metadata["parent_create_time"])) > 0.001):
            return False
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command.append(str(Path(__file__).resolve().parents[2] / "homework_helper.pyw"))
        command.append("--prepare-database-restore")
        result = subprocess.run(command, timeout=7.0, check=False, capture_output=True)
        return result.returncode == 0
    except (OSError, ValueError, KeyError, psutil.Error, subprocess.TimeoutExpired):
        logger.exception("GUI restore preparation did not complete")
        return False


@router.post("/backups/restore")
def restore_backup(payload: RestoreRequest, request: Request) -> Any:
    source = payload.selected_backup()["path"]
    gacha = payload.target == "gacha"
    live_path = payload.live_path
    live_engine = database.gacha_engine if gacha else engine
    prefix = Path(live_path).stem
    reason = "gacha_backup_restore" if gacha else "beholder_backup_restore"
    fault_prefix = "gacha" if gacha else "database"

    def prepare_live() -> None:
        if gacha:
            database.validate_gacha_database(live_path)
        else:
            _strict_prepare_live_database()

    if not _prepare_restore_runtime():
        return JSONResponse(status_code=409, content={
            "code": "database_restore_runtime_not_ready",
            "detail": "데이터 기록 작업의 중지 완료를 확인하지 못해 DB를 교체하지 않았습니다. 앱을 재시작하세요.",
        })
    timestamp = int(time.time() * 1000)
    operation_id = f"{timestamp}.{uuid.uuid4().hex}"
    before_path = os.path.join(data_dir, f"{prefix}.before_beholder_restore.{operation_id}.db")
    restore_tmp = os.path.join(data_dir, f"{prefix}.restore_tmp.{operation_id}.db")
    rollback_tmp = os.path.join(data_dir, f"{prefix}.rollback_tmp.{operation_id}.db")

    # Copy and validate the selected backup before rejecting normal DB traffic.
    try:
        _copy_sqlite_database(source, restore_tmp)
        _require_valid_sqlite_backup(restore_tmp, gacha=gacha)
        # 분리 전 백업을 복원해도 다음 시작에서 옛 이력이 다시 유입되지 않게 한다.
        # 전용 파일과 백업이 모두 없는 최초 복구에서는 원본의 유일한 이력을 유지한다.
        if not gacha and (os.path.exists(database.gacha_db_path) or database.has_gacha_backups(base_dir)):
            with closing(sqlite3.connect(restore_tmp)) as temporary:
                temporary.execute("DROP TABLE IF EXISTS gacha_history")
    except Exception:
        _cleanup_temporary_database(restore_tmp)
        raise

    snapshot = database_coordinator.snapshot()
    try:
        if snapshot.mode == "faulted":
            maintenance = database_coordinator.begin_fault_recovery(reason)
        else:
            maintenance = database_coordinator.begin_maintenance(reason)
    except DatabaseDrainTimeout as exc:
        _cleanup_temporary_database(restore_tmp)
        return database_drain_timeout_response(exc)
    except DatabaseAccessUnavailable as exc:
        _cleanup_temporary_database(restore_tmp)
        return database_access_error_response(exc)
    except DatabaseFaultStatePersistenceError as exc:
        _cleanup_temporary_database(restore_tmp)
        logger.exception("DB restore durable guard 생성 실패")
        return JSONResponse(
            status_code=500,
            content={
                "detail": "database restore failed before live database replacement",
                "code": "database_restore_failed",
                "restore_error": str(exc),
            },
        )

    live_replaced = False
    recovering_fault = snapshot.mode == "faulted"
    try:
        with maintenance:
            try:
                live_engine.dispose()
                if recovering_fault:
                    _copy_raw_database(live_path, before_path)
                elif os.path.exists(live_path):
                    _copy_sqlite_database(live_path, before_path)
                    _require_valid_sqlite_backup(before_path, gacha=gacha)
                if not recovering_fault:
                    _checkpoint_live_database(live_path)
                os.replace(restore_tmp, live_path)
                live_replaced = True
                _remove_database_sidecars(live_path)
                prepare_live()
            except Exception as restore_exc:
                live_engine.dispose()
                if live_replaced:
                    if os.path.exists(before_path):
                        try:
                            if recovering_fault:
                                _copy_raw_database(before_path, rollback_tmp)
                                _replace_raw_database(rollback_tmp, live_path)
                            else:
                                _copy_sqlite_database(before_path, rollback_tmp)
                                _require_valid_sqlite_backup(rollback_tmp, gacha=gacha)
                                _remove_database_sidecars(live_path)
                                os.replace(rollback_tmp, live_path)
                                prepare_live()
                        except Exception as rollback_exc:
                            try:
                                maintenance.mark_faulted(f"{fault_prefix}_restore_rollback_failed")
                            except DatabaseFaultStatePersistenceError:
                                logger.exception(
                                    "DB restore rollback 실패 sentinel 저장 실패; durable guard를 유지합니다."
                                )
                            return JSONResponse(
                                status_code=500,
                                content={
                                    "detail": "database restore and rollback failed",
                                    "code": "database_restore_rollback_failed",
                                    "restore_error": str(restore_exc),
                                    "rollback_error": str(rollback_exc),
                                },
                            )
                        return JSONResponse(
                            status_code=500,
                            content={
                                "detail": "database restore failed and previous database was restored",
                                "code": "database_restore_rolled_back",
                                "restore_error": str(restore_exc),
                            },
                        )
                    try:
                        maintenance.mark_faulted(f"{fault_prefix}_restore_rollback_unavailable")
                    except DatabaseFaultStatePersistenceError:
                        logger.exception(
                            "DB restore rollback 부재 sentinel 저장 실패; durable guard를 유지합니다."
                        )
                    return JSONResponse(
                        status_code=500,
                        content={
                            "detail": "database restore failed and no rollback snapshot was available",
                            "code": "database_restore_rollback_unavailable",
                            "restore_error": str(restore_exc),
                        },
                    )
                return JSONResponse(
                    status_code=500,
                    content={
                        "detail": "database restore failed before live database replacement",
                        "code": "database_restore_failed",
                        "restore_error": str(restore_exc),
                    },
                )
            maintenance.release()
    except DatabaseFaultStatePersistenceError as exc:
        logger.exception("DB restore 성공 후 fault sentinel 정리 실패")
        return JSONResponse(
            status_code=500,
            content={
                "detail": "database restored but safety state could not be cleared",
                "code": "database_restore_sentinel_clear_failed",
                "database_restored": bool(live_replaced),
                "sentinel_clear_error": str(exc),
                "follow_up": "복원된 DB는 유지됩니다. fault sentinel을 확인한 뒤 복구를 다시 실행하세요.",
                "restored_from": source,
                "previous_snapshot": before_path if os.path.exists(before_path) else None,
            },
        )
    finally:
        live_engine.dispose()
        for temporary in (restore_tmp, rollback_tmp):
            _cleanup_temporary_database(temporary)

    from src.api.gacha_history_routes import wake_catalog_sync
    wake_catalog_sync(request)
    return {
        "ok": True,
        "restored_from": source,
        "previous_snapshot": before_path if os.path.exists(before_path) else None,
    }
