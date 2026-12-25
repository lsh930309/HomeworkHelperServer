from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError, IntegrityError
from datetime import datetime
from src.core.gacha_history import check_history_owner, gacha_instant, is_zzz_time_shift, read_history, stardb_profile
from src.data import models
from src.data import schemas
from src.data import beholder
from src.data.data_models import (
    GACHA_HISTORY_PRESETS, gacha_history_preset, normalize_sidebar_mode, SIDEBAR_MODE_DISABLED, SIDEBAR_MODE_VALUES,
)
from src.utils.app_paths import validate_capture_output_path
from src.utils.resource_tracking import (
    STAMINA_RECOVERY_SECONDS_PER_UNIT,
    clamp_percent,
    predict_stamina_value,
    resource_definition,
    resource_recovery_delta,
)
from typing import Any, Optional
from pathlib import Path
import re
import json
import uuid
import time
import logging
import math
import os
import psutil
import threading

from src.data.database import base_dir

logger = logging.getLogger(__name__)
_session_idempotency_lock = threading.Lock()


def _require_snapshot(path: str | None, message: str) -> str:
    if not path:
        raise ValueError(message)
    return path


def _backup_model_snapshot_or_raise(model: Any, *, table: str, reason: str) -> str:
    return _require_snapshot(
        backup_model_snapshot(model, table=table, reason=reason),
        f"{table} 변경 전 백업을 만들지 못했습니다. 데이터 보존을 위해 변경을 중단했습니다.",
    )


def _backup_settings_snapshot_or_raise(settings: models.GlobalSettings, *, reason: str) -> str:
    return _require_snapshot(
        backup_settings_snapshot(settings, reason=reason),
        "설정 변경 전 백업을 만들지 못했습니다. 데이터 보존을 위해 저장을 중단했습니다.",
    )

def db_retry_on_lock(func):
    """데이터베이스 락 발생 시 재시도하는 데코레이터"""
    def wrapper(*args, **kwargs):
        max_retries = 3
        retry_delay = 0.1  # 100ms
        # 가챠 설정의 SQL 예외에는 계정 식별자가 쿼리 인수로 포함될 수 있다.
        private = kwargs.get("actor") == "gacha_history"

        for attempt in range(max_retries):
            try:
                return func(*args, **kwargs)
            except OperationalError as e:
                if "locked" in str(e).lower() and attempt < max_retries - 1:
                    logger.warning(f"DB locked, retrying... (attempt {attempt + 1}/{max_retries})")
                    time.sleep(retry_delay * (attempt + 1))  # 지수 백오프
                else:
                    logger.error(f"DB operation failed after {attempt + 1} attempts: {type(e).__name__ if private else e}")
                    raise
            except IntegrityError as e:
                logger.error(f"DB integrity error: {type(e).__name__ if private else e}")
                raise
            except Exception as e:
                logger.error(f"Unexpected DB error: {type(e).__name__ if private else e}")
                raise

    return wrapper

# process management funcions
def get_processes(db: Session):
    return db.query(models.Process).all()

def get_process_by_id(db: Session, process_id: str):
    return db.query(models.Process).filter(models.Process.id == process_id).first()

@db_retry_on_lock
def create_process(
    db: Session,
    process: schemas.ProcessCreateSchema,
    *,
    actor: str = "process_editor",
    operation_kind: str = "process_create",
    override_token: str | None = None,
):
    process_data = _dump_schema(process)
    _normalize_process_launch_args(process_data)
    provided_id = process_data.pop('id', None)
    process_id = provided_id if provided_id else str(uuid.uuid4())
    guard_columns = {key for key, value in process_data.items() if key in beholder.PROCESS_EDITOR_FIELDS or value is not None} | {"id"}
    operation = beholder.BeholderOperation(
        kind=operation_kind,
        actor=actor,
        allowed_tables={beholder.MANAGED_PROCESSES_TABLE},
        allowed_columns={beholder.MANAGED_PROCESSES_TABLE: beholder.PROCESS_EDITOR_FIELDS},
        evidence={
            "changed_fields": sorted(guard_columns),
            "context": {"process_id": process_id, "process_name": process_data.get("name")},
            "proposed_values": {**process_data, "id": process_id},
        },
        override_token=override_token,
    )
    beholder.guard_process_update(db, None, process_data, operation, guard_columns)
    db_process = models.Process(id=process_id, **process_data)
    db.add(db_process)
    db.commit()
    db.refresh(db_process)
    return db_process

@db_retry_on_lock
def delete_process(
    db: Session,
    process_id: str,
    *,
    actor: str = "process_editor",
    operation_kind: str = "process_delete",
    override_token: str | None = None,
):
    db_process = get_process_by_id(db, process_id)
    if db_process:
        operation = beholder.BeholderOperation(
            kind=operation_kind,
            actor=actor,
            allowed_tables={beholder.MANAGED_PROCESSES_TABLE},
            allowed_columns={beholder.MANAGED_PROCESSES_TABLE: beholder.PROCESS_FIELDS},
            evidence={
                "changed_fields": ["id"],
                "context": {"process_id": process_id, "process_name": db_process.name},
                "proposed_values": {"deleted_process_id": process_id},
            },
            override_token=override_token,
        )
        beholder.guard_process_delete(db, db_process, operation)
        _backup_model_snapshot_or_raise(db_process, table=beholder.MANAGED_PROCESSES_TABLE, reason=operation_kind)
        db.delete(db_process)
        db.commit()
    return db_process

@db_retry_on_lock
def update_process(
    db: Session,
    process_id: str,
    process: schemas.ProcessCreateSchema,
    *,
    actor: str = "process_editor",
    operation_kind: str = "process_update",
    override_token: str | None = None,
):
    db_process = get_process_by_id(db, process_id)
    if db_process:
        update_data = _dump_schema(process, exclude_unset=True)
        _normalize_process_launch_args(update_data)
        update_data.pop("id", None)
        if actor == "process_editor":
            for runtime_field in beholder.PROCESS_RUNTIME_FIELDS:
                update_data.pop(runtime_field, None)
        previous_identity = (db_process.resource_provider, db_process.resource_key, db_process.hoyolab_game_id)
        next_identity = tuple(update_data.get(field, getattr(db_process, field))
                              for field in ("resource_provider", "resource_key", "hoyolab_game_id"))
        reset_fields = set()
        if previous_identity != next_identity:
            reset_fields = {"resource_current", "resource_max", "resource_reserve_current", "resource_reserve_max"}
            if any(
                definition is not None and definition.unit == "count"
                for definition in (resource_definition(*previous_identity[:2]), resource_definition(*next_identity[:2]))
            ):
                reset_fields.update({"resource_percent", "resource_updated_at", "resource_status"})
            update_data.update({field: None for field in reset_fields})
        changed = {key for key, value in update_data.items() if hasattr(db_process, key) and getattr(db_process, key) != value}
        operation = beholder.BeholderOperation(
            kind=operation_kind,
            actor=actor,
            allowed_tables={beholder.MANAGED_PROCESSES_TABLE},
            allowed_columns={beholder.MANAGED_PROCESSES_TABLE: (beholder.PROCESS_EDITOR_FIELDS - {"id"}) | reset_fields},
            evidence={
                "changed_fields": sorted(changed),
                "context": {"process_id": process_id, "process_name": getattr(db_process, "name", None)},
                "proposed_values": {key: update_data.get(key) for key in sorted(changed)},
            },
            override_token=override_token,
        )
        beholder.guard_process_update(db, db_process, update_data, operation, changed)
        if changed:
            _backup_model_snapshot_or_raise(db_process, table=beholder.MANAGED_PROCESSES_TABLE, reason=operation_kind)
        for key, value in update_data.items():
            setattr(db_process, key, value)
        db.commit()
        db.refresh(db_process)
    return db_process

def configure_wuwa_link(
    db: Session, selected_resource_key: str | None = None, *, migrate: bool = False, config=None,
) -> dict[str, Any]:
    """명시적 계정 저장/구버전 이동. GUI 없이도 같은 보호·백업 경계로 실행한다."""
    from src.utils.resource_tracking import WUWA_PROVIDER, WUWA_WAVEPLATE_RESOURCE_KEY, wuwa_role_id
    from src.utils.wuwa_config import WuwaConfig

    config = config if config is not None else WuwaConfig()
    if not migrate and selected_resource_key is not None and wuwa_role_id(selected_resource_key) is None:
        raise ValueError("연결할 명조 계정 정보가 올바르지 않습니다.")

    config_written = False
    try:
        # 연결 선택과 이전 수량 초기화를 자원 관측 writer와 직렬화한다.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        existed = config.exists()
        previous_account = config.load_selected_resource_key()
        rows = db.query(models.Process).filter(models.Process.resource_provider == WUWA_PROVIDER).all()
        candidates = {row.resource_key for row in rows if wuwa_role_id(row.resource_key) is not None}
        if migrate:
            selected_resource_key = previous_account if existed else next(iter(candidates)) if len(candidates) == 1 else None

        changed_rows = []
        normalized_count = cleared_count = 0
        quantity_fields = {"resource_percent", "resource_updated_at", "resource_status", "resource_label",
                           "resource_current", "resource_max", "resource_reserve_current", "resource_reserve_max"}
        for row in rows:
            legacy_account = row.resource_key if wuwa_role_id(row.resource_key) is not None else None
            if legacy_account is None and row.resource_key != WUWA_WAVEPLATE_RESOURCE_KEY:
                continue
            values = {"resource_key": WUWA_WAVEPLATE_RESOURCE_KEY}
            account_for_values = legacy_account if legacy_account is not None else previous_account
            if selected_resource_key is None or account_for_values != selected_resource_key:
                values.update({field: None for field in quantity_fields})
            changed = {field for field, value in values.items() if getattr(row, field) != value}
            if not changed:
                continue
            operation = beholder.BeholderOperation(
                kind="wuwa_link_migration" if migrate else "wuwa_link_update", actor="resource_settings",
                allowed_tables={beholder.MANAGED_PROCESSES_TABLE},
                allowed_columns={beholder.MANAGED_PROCESSES_TABLE: {"resource_key"} | quantity_fields},
                evidence={"changed_fields": sorted(changed), "context": {"process_id": row.id}},
            )
            beholder.guard_process_update(db, row, values, operation, changed)
            _backup_model_snapshot_or_raise(row, table=beholder.MANAGED_PROCESSES_TABLE, reason=operation.kind)
            normalized_count += int("resource_key" in changed)
            cleared_count += int(bool(changed & quantity_fields))
            changed_rows.append((row, values))

        write_config = not existed or previous_account != selected_resource_key
        for row, values in changed_rows:
            for field, value in values.items():
                setattr(row, field, value)
        db.flush()
        if write_config:
            if not config.save_account(selected_resource_key):
                raise ValueError("명조 연결 설정을 저장하지 못했습니다. 기존 데이터를 유지했습니다.")
            config_written = True
        db.commit()
    except Exception:
        try:
            if config_written:
                restored = config.save_account(previous_account) if existed else config.remove_created_account()
                if not restored:
                    raise RuntimeError("명조 연결 저장에 실패했고 이전 연결도 복원하지 못했습니다. 앱을 종료한 뒤 복구가 필요합니다.") from None
        finally:
            db.rollback()
        raise
    return {"connected": selected_resource_key is not None, "migrated": bool(migrate and not existed),
            "selection_required": selected_resource_key is None and len(candidates) > 1,
            "normalized_count": normalized_count, "cleared_count": cleared_count}


def _count_observation_matches_projection(
    base_count: int | None,
    maximum: int | None,
    base_timestamp: float | None,
    observed_count: int | None,
    observed_at: float | None,
    *,
    recovery_seconds_per_unit: int,
) -> bool:
    # 줄어든 상한 밖의 기존 기준 수량이나 유효하지 않은 새 관측은 그대로 검증한다.
    return (
        base_count is not None and maximum is not None and base_count <= maximum and base_timestamp is not None
        and observed_count is not None and observed_at is not None and math.isfinite(observed_at) and observed_at >= 0
        and predict_stamina_value(
            base_count, maximum, base_timestamp, now=observed_at, recovery_seconds_per_unit=recovery_seconds_per_unit,
        ) == observed_count
    )


def _stamina_observation_values(
    process: models.Process,
    current: int | None,
    maximum: int | None,
    observed_at: float | None,
) -> dict[str, Any]:
    """Keep the recovery anchor when the observed count matches its projection."""
    values = {"stamina_current": current, "stamina_max": maximum, "stamina_updated_at": observed_at}
    values = {key: value for key, value in values.items() if value is not None}
    if _count_observation_matches_projection(
        process.stamina_current, maximum if maximum is not None else process.stamina_max,
        process.stamina_updated_at, current, observed_at, recovery_seconds_per_unit=STAMINA_RECOVERY_SECONDS_PER_UNIT,
    ):
        values.pop("stamina_current", None)
        values.pop("stamina_updated_at", None)
    return values


def _resource_observation_values(
    process: models.Process,
    percent: float | None,
    observed_at: float | None,
    status: str | None,
    label: str | None,
    *,
    resource_current: int | None = None,
    resource_max: int | None = None,
    resource_reserve_current: int | None = None,
    resource_reserve_max: int | None = None,
) -> dict[str, Any]:
    """Store metadata independently from the successful value's recovery anchor."""
    values = {"resource_status": status, "resource_label": label}
    values = {key: value for key, value in values.items() if value is not None}
    if status not in (None, "ok"):
        return values
    definition = resource_definition(process.resource_provider, process.resource_key)
    if definition is not None and definition.unit == "count":
        if resource_current is None or resource_max is None:
            return values
        values.update(
            resource_current=resource_current, resource_max=resource_max,
            resource_reserve_current=resource_reserve_current, resource_reserve_max=resource_reserve_max,
            resource_percent=None, resource_label=None, resource_updated_at=observed_at,
        )
        if _count_observation_matches_projection(
            process.resource_current, resource_max, process.resource_updated_at, resource_current, observed_at,
            recovery_seconds_per_unit=definition.recovery_seconds_per_unit,
        ):
            values.pop("resource_current")
            values.pop("resource_updated_at")
        return values
    if percent is None:
        return values
    full_recovery_seconds = definition.full_recovery_seconds if definition is not None else None
    # 범위를 벗어난 관측이 기존 Beholder 검사를 통과하지 않도록 반올림하지 않는다.
    observed_percent = round(float(percent), 1) if full_recovery_seconds is not None and 0 <= float(percent) <= 100 else percent
    if (
        observed_at is not None and math.isfinite(observed_at) and observed_at >= 0
        and process.resource_updated_at is not None
    ):
        predicted = process.resource_percent
        if full_recovery_seconds is not None:
            predicted = clamp_percent(predicted)
            if predicted is not None:
                elapsed = observed_at - process.resource_updated_at
                recovered = resource_recovery_delta(elapsed, full_recovery_seconds=full_recovery_seconds)
                predicted = round(clamp_percent(predicted + recovered), 1)
        if predicted is not None and predicted == observed_percent:
            return values
    values["resource_percent"] = observed_percent
    if observed_at is not None:
        values["resource_updated_at"] = observed_at
    return values


@db_retry_on_lock
def update_process_stamina(
    db: Session,
    process_id: str,
    *,
    stamina_current: int,
    stamina_max: int,
    stamina_updated_at: float,
    resource_reserve_current: int | None = None,
    resource_reserve_max: int | None = None,
    actor: str = "runtime_stamina_tracker",
    operation_kind: str = "process_stamina_update",
    override_token: str | None = None,
    validate_observation=None,
):
    if validate_observation is not None:
        validate_observation(db)
    db_process = get_process_by_id(db, process_id)
    if db_process:
        update_data = _stamina_observation_values(db_process, stamina_current, stamina_max, stamina_updated_at)
        # 새 서버 관측에 없는 값은 unknown으로 바꾸고 이전 관측의 초과량을 섞지 않는다.
        update_data.update(resource_reserve_current=resource_reserve_current, resource_reserve_max=resource_reserve_max)
        changed = {key for key, value in update_data.items() if getattr(db_process, key) != value}
        operation = beholder.BeholderOperation(
            kind=operation_kind,
            actor=actor,
            allowed_tables={beholder.MANAGED_PROCESSES_TABLE},
            allowed_columns={beholder.MANAGED_PROCESSES_TABLE: {"stamina_current", "stamina_max", "stamina_updated_at",
                                                              "resource_reserve_current", "resource_reserve_max"}},
            evidence={
                "changed_fields": sorted(changed),
                "context": {"process_id": process_id, "process_name": getattr(db_process, "name", None)},
                "proposed_values": {key: update_data.get(key) for key in sorted(changed)},
            },
            override_token=override_token,
        )
        beholder.guard_process_update(db, db_process, update_data, operation, changed)
        if changed:
            _backup_model_snapshot_or_raise(db_process, table=beholder.MANAGED_PROCESSES_TABLE, reason=operation_kind)
        for key, value in update_data.items():
            setattr(db_process, key, value)
        db.commit()
        db.refresh(db_process)
    return db_process


@db_retry_on_lock
def update_process_resource(
    db: Session,
    process_id: str,
    *,
    resource_percent: float | None,
    resource_updated_at: float | None,
    resource_status: str | None,
    resource_label: str | None = None,
    resource_current: int | None = None,
    resource_max: int | None = None,
    resource_reserve_current: int | None = None,
    resource_reserve_max: int | None = None,
    actor: str = "resource_tracker",
    operation_kind: str = "process_resource_update",
    override_token: str | None = None,
    validate_observation=None,
):
    if validate_observation is not None:
        validate_observation(db)
    db_process = get_process_by_id(db, process_id)
    if db_process:
        update_data = _resource_observation_values(
            db_process, resource_percent, resource_updated_at, resource_status, resource_label,
            resource_current=resource_current, resource_max=resource_max,
            resource_reserve_current=resource_reserve_current, resource_reserve_max=resource_reserve_max,
        )
        changed = {key for key, value in update_data.items() if getattr(db_process, key) != value}
        operation = beholder.BeholderOperation(
            kind=operation_kind,
            actor=actor,
            allowed_tables={beholder.MANAGED_PROCESSES_TABLE},
            allowed_columns={beholder.MANAGED_PROCESSES_TABLE: {"resource_percent", "resource_updated_at", "resource_status", "resource_label",
                                                              "resource_current", "resource_max", "resource_reserve_current", "resource_reserve_max"}},
            evidence={
                "changed_fields": sorted(changed),
                "context": {"process_id": process_id, "process_name": getattr(db_process, "name", None)},
                "proposed_values": {key: update_data.get(key) for key in sorted(changed)},
            },
            override_token=override_token,
        )
        beholder.guard_process_update(db, db_process, update_data, operation, changed)
        if changed:
            _backup_model_snapshot_or_raise(db_process, table=beholder.MANAGED_PROCESSES_TABLE, reason=operation_kind)
        for key, value in update_data.items():
            setattr(db_process, key, value)
        db.commit()
        db.refresh(db_process)
    return db_process


@db_retry_on_lock
def update_process_runtime_state(
    db: Session,
    process_id: str,
    *,
    last_played_timestamp: float | None = None,
    stamina_current: int | None = None,
    stamina_max: int | None = None,
    stamina_updated_at: float | None = None,
    resource_percent: float | None = None,
    resource_updated_at: float | None = None,
    resource_status: str | None = None,
    resource_label: str | None = None,
    actor: str = "process_monitor",
    operation_kind: str = "process_runtime_state_update",
    override_token: str | None = None,
):
    db_process = get_process_by_id(db, process_id)
    if db_process:
        update_data = {"last_played_timestamp": last_played_timestamp}
        update_data = {key: value for key, value in update_data.items() if value is not None}
        update_data.update(_stamina_observation_values(db_process, stamina_current, stamina_max, stamina_updated_at))
        update_data.update(_resource_observation_values(
            db_process, resource_percent, resource_updated_at, resource_status, resource_label,
        ))
        changed = {key for key, value in update_data.items() if getattr(db_process, key) != value}
        operation = beholder.BeholderOperation(
            kind=operation_kind,
            actor=actor,
            allowed_tables={beholder.MANAGED_PROCESSES_TABLE},
            allowed_columns={
                beholder.MANAGED_PROCESSES_TABLE: {
                    "last_played_timestamp",
                    "stamina_current",
                    "stamina_max",
                    "stamina_updated_at",
                    "resource_percent",
                    "resource_updated_at",
                    "resource_status",
                    "resource_label",
                }
            },
            evidence={
                "changed_fields": sorted(changed),
                "context": {"process_id": process_id, "process_name": getattr(db_process, "name", None)},
                "proposed_values": {key: update_data.get(key) for key in sorted(changed)},
            },
            override_token=override_token,
        )
        beholder.guard_process_update(db, db_process, update_data, operation, changed)
        if changed:
            _backup_model_snapshot_or_raise(db_process, table=beholder.MANAGED_PROCESSES_TABLE, reason=operation_kind)
        for key, value in update_data.items():
            setattr(db_process, key, value)
        db.commit()
        db.refresh(db_process)
    return db_process

# shortcut management functions
def get_shortcut_by_id(db: Session, shortcut_id: str):
    return db.query(models.WebShortcut).filter(models.WebShortcut.id == shortcut_id).first()

def get_shortcuts(db: Session, skip: int = 0, limit: int = 100):
    return db.query(models.WebShortcut).offset(skip).limit(limit).all()

@db_retry_on_lock
def create_shortcut(
    db: Session,
    shortcut: schemas.WebShortcutCreate,
    *,
    actor: str = "web_shortcut_editor",
    operation_kind: str = "shortcut_create",
    override_token: str | None = None,
):
    shortcut_data = _dump_schema(shortcut)
    provided_id = shortcut_data.pop('id', None)
    shortcut_id = provided_id if provided_id else str(uuid.uuid4())
    _guard_write(
        db,
        table=beholder.WEB_SHORTCUTS_TABLE,
        columns={key for key, value in shortcut_data.items() if key in beholder.WEB_SHORTCUT_EDITOR_FIELDS or value is not None} | {"id"},
        actor=actor,
        operation_kind=operation_kind,
        allowed_fields=beholder.WEB_SHORTCUT_EDITOR_FIELDS,
        context={"shortcut_id": shortcut_id, "shortcut_name": shortcut_data.get("name")},
        override_token=override_token,
        proposed_values={**shortcut_data, "id": shortcut_id},
    )
    db_shortcut = models.WebShortcut(id=shortcut_id, **shortcut_data)
    db.add(db_shortcut)
    db.commit()
    db.refresh(db_shortcut)
    return db_shortcut

@db_retry_on_lock
def update_shortcut(
    db: Session,
    shortcut_id: str,
    shortcut: schemas.WebShortcutCreate,
    *,
    actor: str = "web_shortcut_editor",
    operation_kind: str = "shortcut_update",
    override_token: str | None = None,
):
    db_shortcut = get_shortcut_by_id(db, shortcut_id)
    if db_shortcut:
        update_data = _dump_schema(shortcut, exclude_unset=True)
        update_data.pop("id", None)
        explicit_refresh_disable_clear = (
            "refresh_time_str" in update_data
            and update_data.get("refresh_time_str") is None
            and "last_reset_timestamp" in update_data
            and update_data.get("last_reset_timestamp") is None
        )
        if actor == "web_shortcut_editor" and not explicit_refresh_disable_clear:
            update_data.pop("last_reset_timestamp", None)
        changed = {key for key, value in update_data.items() if hasattr(db_shortcut, key) and getattr(db_shortcut, key) != value}
        allowed_fields = beholder.WEB_SHORTCUT_EDITOR_FIELDS - {"id"}
        if explicit_refresh_disable_clear and "refresh_time_str" in changed:
            allowed_fields = allowed_fields | {"last_reset_timestamp"}
        _guard_write(
            db,
            table=beholder.WEB_SHORTCUTS_TABLE,
            columns=changed,
            actor=actor,
            operation_kind=operation_kind,
            allowed_fields=allowed_fields,
            context={"shortcut_id": shortcut_id, "shortcut_name": getattr(db_shortcut, "name", None)},
            override_token=override_token,
            proposed_values={key: update_data.get(key) for key in sorted(changed)},
        )
        if changed:
            _backup_model_snapshot_or_raise(db_shortcut, table=beholder.WEB_SHORTCUTS_TABLE, reason=operation_kind)
        for key, value in update_data.items():
            setattr(db_shortcut, key, value)
        db.commit()
        db.refresh(db_shortcut)
    return db_shortcut

@db_retry_on_lock
def delete_shortcut(
    db: Session,
    shortcut_id: str,
    *,
    actor: str = "web_shortcut_editor",
    operation_kind: str = "shortcut_delete",
    override_token: str | None = None,
):
    db_shortcut = get_shortcut_by_id(db, shortcut_id)
    if db_shortcut:
        _guard_write(
            db,
            table=beholder.WEB_SHORTCUTS_TABLE,
            columns={"id"},
            actor=actor,
            operation_kind=operation_kind,
            allowed_fields=beholder.WEB_SHORTCUT_EDITOR_FIELDS,
            context={"shortcut_id": shortcut_id, "shortcut_name": db_shortcut.name},
            override_token=override_token,
            proposed_values={"deleted_shortcut_id": shortcut_id},
        )
        _backup_model_snapshot_or_raise(db_shortcut, table=beholder.WEB_SHORTCUTS_TABLE, reason=operation_kind)
        db.delete(db_shortcut)
        db.commit()
    return db_shortcut

def _dump_schema(model: Any, **kwargs: Any) -> dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump(**kwargs)
    return model.dict(**kwargs)


def _normalize_process_launch_args(data: dict[str, Any]) -> None:
    if "launch_args" in data:
        data["launch_args"] = str(data.get("launch_args") or "").strip()
    if "launch_args_enabled" in data:
        data["launch_args_enabled"] = bool(data.get("launch_args_enabled"))


def _model_to_dict(model: Any) -> dict[str, Any]:
    return {column.name: getattr(model, column.name) for column in model.__table__.columns}


def _safe_snapshot_segment(value: Any) -> str:
    text = str(value if value is not None else "row")
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("._") or "row"


def backup_model_snapshot(model: Any, *, table: str, reason: str, max_backups: int = 50) -> str | None:
    try:
        backup_dir = Path(base_dir) / "backups" / "mutations" / table
        backup_dir.mkdir(parents=True, exist_ok=True)
        safe_table = _safe_snapshot_segment(table)
        safe_model_id = _safe_snapshot_segment(getattr(model, "id", "row"))
        safe_reason = _safe_snapshot_segment(reason)
        path = backup_dir / f"{safe_table}.{safe_model_id}.{int(time.time() * 1000)}.{safe_reason}.json"
        payload = {
            "created_at": time.time(),
            "reason": reason,
            "table": table,
            "row": _model_to_dict(model),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        snapshots = sorted(
            backup_dir.glob(f"{safe_table}.{safe_model_id}.*.json"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for old in snapshots[max_backups:]:
            old.unlink(missing_ok=True)
        return str(path)
    except Exception as exc:
        logger.warning("%s snapshot backup failed: %s", table, exc)
        return None


def _guard_write(
    db: Session,
    *,
    table: str,
    columns: set[str],
    actor: str,
    operation_kind: str,
    allowed_fields: set[str],
    context: dict[str, Any] | None = None,
    override_token: str | None = None,
    proposed_values: dict[str, Any] | None = None,
) -> beholder.BeholderOperation:
    operation = beholder.BeholderOperation(
        kind=operation_kind,
        actor=actor,
        allowed_tables={table},
        allowed_columns={table: allowed_fields},
        evidence={
            "changed_fields": sorted(columns),
            "context": context or {},
            "proposed_values": proposed_values or {},
        },
        override_token=override_token,
    )
    beholder.guard_table_write(db, operation, table, columns)
    return operation


class GachaHistoryConflict(ValueError):
    """기존 기록과 상충하는 입력은 한 건도 반영하지 않는다."""


def get_gacha_history(db: Session, *, game: str, server: str, uid: str) -> dict:
    check_history_owner(game=game, server=server, uid=uid)
    history = models.GachaHistory
    rows = db.query(history).filter_by(game=game, server=server, uid=uid).order_by(history.id)
    return {"game": game, "server": server, "uid": uid, "records": [row.record for row in rows]}


def get_gacha_catalog_items(
    db: Session, *, game: str | None = None, item_id: str | None = None,
) -> list[tuple[str, str, str | None]]:
    """계정과 시각은 읽지 않고 도감 대조에 필요한 고유 품목과 등급만 반환한다."""
    history = models.GachaHistory
    item = history.record["item_id"].as_string()
    rows = db.query(history.game, item, history.record["rank"].as_string()).filter(
        history.game.in_(("wuwa", "zzz", "gfl2")), item.is_not(None),
    )
    if game is not None:
        rows = rows.filter(history.game == game)
    if item_id is not None:
        rows = rows.filter(item == item_id)
    return [tuple(row) for row in rows.distinct()]


def get_gacha_history_targets(db: Session) -> dict:
    """대상이 없는 최초 조회는 기본 설정 행을 만들지 않는다."""
    return db.query(models.GlobalSettings.gacha_history_targets).filter_by(id=1).scalar() or {}


def get_active_gacha_target(db: Session, game: str) -> dict:
    """감시에서 확인한 유일한 실행과 수집 동의가 함께 있어야 한다."""
    if game not in GACHA_HISTORY_PRESETS:
        raise ValueError("지원하지 않는 게임입니다.")
    target = get_gacha_history_targets(db).get(game)
    if not target:
        return {}
    session = models.ProcessSession
    monitored = db.query(
        session.id, session.process_id, session.lease_token, models.Process.user_preset_id, models.Process.monitoring_path,
    ).join(
        models.Process, models.Process.id == session.process_id,
    ).filter(
        session.end_timestamp.is_(None),
        session.session_status == "open",
        session.session_owner == "process_monitor",
    )
    active = [row for row in monitored if gacha_history_preset(row) == GACHA_HISTORY_PRESETS[game]]
    if len(active) != 1 or not active[0].lease_token:
        return {}
    row = active[0]
    return {
        "game": game, "server": target["server"], "uid": target["uid"],
        "process_id": row.process_id, "session_id": row.id, "runtime_token": row.lease_token,
    }


def set_gacha_history_target(db: Session, game: str, target: dict | None) -> dict:
    if not isinstance(game, str) or game not in GACHA_HISTORY_PRESETS:
        raise ValueError("지원하지 않는 게임입니다.")
    if target is not None:
        server, uid = target.get("server"), target.get("uid")
        check_history_owner(game=game, server=server, uid=uid)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", server) or not re.fullmatch(r"[0-9]+", uid) or not uid.strip("0"):
            raise ValueError("대상 서버와 계정을 확인하세요.")
        target = {"server": server, "uid": uid}

    # 게임별 변경을 한 설정에 병합하므로 다른 게임의 동시 변경과 직렬화한다.
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    # 최초 등록도 기본 설정 생성과 같은 트랜잭션에서 완료한다.
    settings = get_settings(db, commit_default=False)
    targets = dict(settings.gacha_history_targets)
    if target is None:
        targets.pop(game, None)
    else:
        targets[game] = target
    patch_settings(
        db, {"gacha_history_targets": targets}, actor="gacha_history",
        operation_kind="gacha_history_target", allowed_fields={"gacha_history_targets"},
    )
    return {"enabled": target is not None}


def _dashboard_gacha_batch(game: str, batch: list[dict]) -> tuple[list[dict], bool]:
    """같은 시각의 순번이 모두 확인될 때만 최신순으로 나열한다."""
    if len(batch) == 1:
        return batch, False
    if game == "wuwa":
        by_group = {r["group"]: r for r in batch if r["is_sorted"]}
        if len(batch) == 10 and by_group.keys() == set(range(1, 11)):
            return [by_group[i] for i in range(10, 0, -1)], True
    elif game == "gfl2":
        # 수집한 발주의 묶음 내 순번은 과거순이다.
        if all(row.get("is_sorted") and row.get("group") == i for i, row in enumerate(batch, 1)):
            return batch[::-1], True
    else:
        # 기록 ID는 숫자 문자열이다. 선행 0만 다른 ID나 수동 입력이 섞이면 순서를 단정하지 않는다.
        by_id = {r["record_id"].lstrip("0"): r for r in batch if not r.get("manual")}
        if "" not in by_id and len(by_id) == len(batch):
            newest = sorted(by_id, key=lambda value: (len(value), value), reverse=True)
            return [by_id[value] for value in newest], True
    return batch, False


def dashboard_gacha_labels(owners):
    """같은 서버에서 끝자리가 겹칠 때는 전체 UID 정렬 순으로 표기를 구분한다."""
    labels = {}
    for owner in sorted(owners):
        game, server, uid = owner
        masked = "••••" + (uid[-4:] if len(uid) > 4 and uid.isdecimal() else "")
        key = game, server, masked
        labels[key] = labels.get(key, 0) + 1
        if labels[key] > 1:
            masked += f" ({labels[key]})"
        yield owner, masked


def get_dashboard_gacha_uid(db: Session, *, game: str, server: str, uid_masked: str) -> str:
    """화면에서 선택한 계정을 현재 목록에서 찾는다. 백업의 전체 UID는 별도로 대조한다."""
    history = models.GachaHistory
    rows = db.query(history.uid).filter_by(game=game, server=server).distinct()
    owners = {(game, server, uid) for uid, in rows}
    target = get_gacha_history_targets(db).get(game)
    if target and target["server"] == server:
        owners.add((game, server, target["uid"]))
    for (_, _, uid), masked in dashboard_gacha_labels(owners):
        if masked == uid_masked:
            return uid
    raise ValueError("현재 대시보드에 없는 계정입니다.")


def get_dashboard_gacha_history(db: Session) -> dict:
    """저장 이력과 현재 수집 대상을 합쳐 대시보드 표시용 필드만 반환한다."""
    targets = {
        (game, target["server"], target["uid"])
        for game, target in get_gacha_history_targets(db).items()
    }
    grouped = {owner: {} for owner in targets}
    history = models.GachaHistory
    # 순번이 불확실한 명조 묶음은 저장된 위치 순서를 유지한다.
    rows = db.query(history.game, history.server, history.uid, history.record).order_by(
        history.game, history.server, history.uid, history.source_key, history.position,
    )
    for game, server, uid, record in rows:
        instant = datetime.fromisoformat(gacha_instant(record))
        # 명조와 소전2는 배너 유형별, 호요버스는 계정별로 순서를 구분한다.
        batch_key = instant, record["banner_type"] if game in ("wuwa", "gfl2") else ""
        batches = grouped.setdefault((game, server, uid), {})
        batches.setdefault(batch_key, []).append(record)

    accounts = []
    for owner, masked in dashboard_gacha_labels(grouped):
        game, server, _ = owner
        batches = grouped[owner]
        records = []
        for (instant, _), batch in sorted(batches.items(), key=lambda item: item[0][0], reverse=True):
            ordered, known = _dashboard_gacha_batch(game, batch)
            local_time = instant.astimezone().isoformat()
            for record in ordered:
                records.append({
                    "time": local_time,
                    "banner_scheme": "rng.moe" if "timestamp_ms" in record else "game",
                    "banner_type": record["banner_type"],
                    "banner_id": record.get("banner_id"),
                    "item_id": record["item_id"],
                    "name": record.get("name"),
                    "rank": record.get("rank"),
                    **({"order_known": True} if known else {}),
                })
        accounts.append({
            "game": game,
            "server": server,
            "uid_masked": masked,
            "collection_enabled": owner in targets,
            "records": records,
        })
    return {"accounts": accounts}


def _same_gacha_record(game: str, left: dict, right: dict, *, importing: bool) -> bool:
    if not importing:
        # 가져올 때 호스트가 붙인 출처만 맞춰 보고 원본의 모든 획득 정보는 그대로 대조한다.
        if right.get("source") == "stardb":
            return {**left, "source": "stardb"} == right
        return left == right
    # 같은 계정·기록 ID(명조와 소전2는 유형·시각·순번)끼리만 호출한다.
    if left["item_id"] != right["item_id"] or left["time"] != right["time"]:
        return False
    if game == "gfl2":
        # 회차 ID는 양쪽 모두 값이 있을 때만 비교한다. 저장분만 비어 있으면 수집할 때 채운다.
        return left["rank"] == right["rank"] and (
            left["banner_id"] is None or right["banner_id"] is None or left["banner_id"] == right["banner_id"]
        )
    # rng.moe와 UIGF는 배너 유형 코드 체계가 다르다. 같은 형식이면 유형도 일치해야 한다.
    return (left["banner_type"] == right["banner_type"]
            or ("timestamp_ms" in left) != ("timestamp_ms" in right))


def _gacha_plan(db: Session, owner: dict, data: dict, *, confirm_server: bool, mode: str, site: str | None = None):
    """직접 저장과 백업 미리보기 모두 같은 소유자·묶음 단위로 판정한다.

    추가할 기록과 함께, 회차 ID만 비어 있어 채워야 하는 저장 행(소녀전선2 수집)을 돌려준다.
    """
    parsed = read_history(data, **owner, collecting=mode == "collect")
    if type(confirm_server) is not bool:
        raise ValueError("서버 확인 값이 올바르지 않습니다.")

    game = owner["game"]
    grouped = game in ("wuwa", "gfl2")
    importing = mode != "save"
    from_stardb = mode == "import" and stardb_profile(data, parsed) is not None
    # 대시보드의 사이트 선택은 출처를 지정하지 않는다. 판독한 형식과 일치해야 한다.
    if site is not None and not (
        (site == "stardb" and from_stardb) or (site == "rngmoe" and parsed.get("format") == "rng.moe")
    ):
        raise ValueError("선택한 사이트에서 내보낸 젠존제 백업이 필요합니다.")
    records = parsed["records"]
    reasons = set()
    if not parsed["server_verified"] and not confirm_server:
        reasons.add("server_unconfirmed")

    groups: dict[str, list] = {}
    entries = []
    times = []
    for record in records:
        if record["offset_minutes"] is None:
            reasons.add("missing_timezone")
            continue
        instant = gacha_instant(record)
        times.append(instant)
        if "server_unconfirmed" in reasons:
            continue
        if parsed["lang"] is not None:
            record["lang"] = parsed["lang"]
        if from_stardb:
            record["source"] = "stardb"
        key = f'{record["banner_type"]}/{instant}' if grouped else record["record_id"]
        group = groups.setdefault(key, [])
        entries.append((key, len(group), record))
        group.append({**record, "time": instant, "offset_minutes": 0})

    history = models.GachaHistory
    stored: dict[str, list] = {}
    stored_rows: dict[str, list] = {}
    keys = list(groups)
    for start in range(0, len(keys), 500):
        rows = db.query(history).filter_by(**owner).filter(
            history.source_key.in_(keys[start:start + 500])
        ).order_by(history.position)
        for row in rows:
            stored.setdefault(row.source_key, []).append(
                {**row.record, "time": gacha_instant(row.record), "offset_minutes": 0}
            )
            stored_rows.setdefault(row.source_key, []).append(row)

    new_keys = set()
    fills = []
    duplicates = 0
    time_shifted = 0
    for key, group in groups.items():
        if any(record["item_id"] is None for record in group):
            reasons.add("missing_item")
            continue
        if game == "wuwa" and (len(group) not in (1, 10)
                               or (len(group) == 1 and group[0]["group"] not in (None, 0, 1))):
            reasons.add("incomplete_group")
            continue
        # 개별 ID는 입력 안에서도 중복될 수 있다. 시각 묶음은 반복 획득을 그대로 비교한다.
        if not grouped and any(not _same_gacha_record(game, group[0], row, importing=importing) for row in group[1:]):
            reasons.add("conflict")
            continue
        if key in stored:
            unique = group if grouped else group[:1]
            if len(unique) != len(stored[key]) or any(
                not _same_gacha_record(game, a, b, importing=importing)
                for a, b in zip(unique, stored[key])
            ):
                if (mode == "import" and game == "zzz" and len(group) == len(stored[key]) == 1
                        and is_zzz_time_shift(group[0], stored[key][0])):
                    time_shifted += 1
                else:
                    reasons.add("conflict")
                    continue
            duplicates += len(group)
            if game == "gfl2":
                # 소녀전선2는 수집으로만 들어온다. 같은 발주인데 저장분의 회차 ID만 비어 있으면
                # 게임 서버가 준 값으로 채운다. 저장분에 값이 있으면 건드리지 않는다.
                fills += [
                    (row, record["banner_id"]) for record, row in zip(group, stored_rows[key])
                    if row.record["banner_id"] is None and record["banner_id"] is not None
                ]
        else:
            new_keys.add(key)
            if not grouped:
                duplicates += len(group) - 1

    additions = [
        entry for entry in entries if entry[0] in new_keys and (grouped or entry[1] == 0)
    ]
    preview = {
        **owner, "total": len(records), "new": len(additions), "duplicates": duplicates,
        "held": len(records) - len(additions) - duplicates, "reasons": sorted(reasons),
        "start": min(times, default=None), "end": max(times, default=None),
    }
    if time_shifted:
        preview["time_shifted"] = time_shifted
    return preview, additions, fills


def _append_gacha_history(db: Session, owner: dict, additions: list, fills: list = ()) -> int:
    """새 기록 추가와 빈 회차 ID 채우기를 한 번에 커밋한다. 추가한 건수를 돌려준다."""
    if not additions and not fills:
        return 0
    try:
        fields = {"game", "server", "uid", "source_key", "position", "record"}
        _guard_write(
            db, table=models.GachaHistory.__tablename__, columns=fields, allowed_fields=fields,
            actor="gacha_history", operation_kind="gacha_history_append",
        )
        db.add_all([
            models.GachaHistory(**owner, source_key=key, position=position, record=record)
            for key, position, record in additions
        ])
        for row, banner_id in fills:
            row.record = {**row.record, "banner_id": banner_id}
        db.commit()
        return len(additions)
    except Exception:
        db.rollback()
        raise


def save_gacha_history(db: Session, *, game: str, server: str, uid: str, data: dict) -> dict:
    """직접 저장은 입력의 서버 근거가 필요하고 기존 기록의 모든 필드를 대조한다."""
    owner = {"game": game, "server": server, "uid": uid}
    preview, additions, _ = _gacha_plan(db, owner, data, confirm_server=False, mode="save")
    if "conflict" in preview["reasons"]:
        raise GachaHistoryConflict("저장된 가챠 기록과 내용 또는 횟수가 다릅니다.")
    if preview["reasons"]:
        raise ValueError("서버, 품목, 시간대 또는 묶음을 확인할 수 없습니다.")
    return {"inserted": _append_gacha_history(db, owner, additions)}


def import_gacha_history(
    db: Session, *, game: str, server: str, uid: str, data: dict,
    confirm_server: bool = False, expected: dict | None = None, site: str | None = None,
) -> dict:
    """미리보기는 읽기 전용이다. 사용자가 확인한 집계가 여전히 맞을 때만 반영한다."""
    owner = {"game": game, "server": server, "uid": uid}
    preview, additions, _ = _gacha_plan(db, owner, data, confirm_server=confirm_server, mode="import", site=site)
    if expected is None:
        return preview
    if preview["reasons"] or expected != preview:
        raise GachaHistoryConflict("미확정 기록이 있거나 미리보기 결과가 변경됐습니다.")
    return {**preview, "inserted": _append_gacha_history(db, owner, additions)}


def collect_gacha_history(
    db: Session, *, game: str, server: str, uid: str, process_id: str,
    session_id: int | None, runtime_token: str | None, data: dict,
) -> dict:
    """외부 조회가 끝난 뒤 해당 계정·실행이 여전히 유효한 경우에만 이력을 병합한다."""
    if (not isinstance(game, str) or game not in GACHA_HISTORY_PRESETS
            or not isinstance(process_id, str) or not process_id):
        raise ValueError("게임 등록을 확인하세요.")
    hoyolab = game == "zzz" and session_id is None and runtime_token is None
    if not hoyolab and (type(session_id) is not int or not isinstance(runtime_token, str) or not runtime_token):
        raise ValueError("실행 중인 게임의 세션이 필요합니다.")

    # 이력 커밋이 끝날 때까지 호스트의 계정 전환과 세션 종료를 막는다.
    # 두 엔진을 한 세션에서 커밋하면 호스트 잠금이 먼저 풀릴 수 있다.
    with Session(bind=db.get_bind()) as host:
        host.connection().exec_driver_sql("BEGIN IMMEDIATE")
        owner = {"game": game, "server": server, "uid": uid}
        if hoyolab:
            registered = host.query(models.Process.id).filter_by(
                id=process_id, user_preset_id=GACHA_HISTORY_PRESETS[game],
            )
            if registered.first() is None or get_gacha_history_targets(host).get(game) != {"server": server, "uid": uid}:
                raise GachaHistoryConflict("게임 등록 또는 가챠 수집 대상이 변경됐습니다.")
        elif get_active_gacha_target(host, game) != {
            **owner, "process_id": process_id, "session_id": session_id, "runtime_token": runtime_token,
        }:
            raise GachaHistoryConflict("게임 실행 또는 가챠 수집 대상이 변경됐습니다.")
        preview, additions, fills = _gacha_plan(db, owner, data, confirm_server=False, mode="collect")
        if preview["reasons"]:
            raise GachaHistoryConflict("확정할 수 없는 가챠 기록이 있습니다.")
        return {"inserted": _append_gacha_history(db, owner, additions, fills)}


def _settings_to_dict(settings: models.GlobalSettings) -> dict[str, Any]:
    fields = beholder.allowed_settings_fields_for_actor("settings_full_update")
    fields.add("gacha_history_targets")
    return {field: getattr(settings, field) for field in fields if hasattr(settings, field)}


def _changed_fields(settings: models.GlobalSettings, update_data: dict[str, Any]) -> set[str]:
    return {key for key, value in update_data.items() if hasattr(settings, key) and getattr(settings, key) != value}


def _validate_screenshot_directory_update(update_data: dict[str, Any], changed: set[str]) -> None:
    if "screenshot_save_dir" in changed and update_data["screenshot_save_dir"] != "":
        validate_capture_output_path(update_data["screenshot_save_dir"])


def _normalize_sidebar_settings_update(current_settings: models.GlobalSettings, update_data: dict[str, Any]) -> None:
    """sidebar_mode와 legacy sidebar_enabled bool을 일관되게 동기화합니다."""
    if "sidebar_mode" not in update_data and "sidebar_enabled" not in update_data:
        return
    legacy_enabled = update_data.get(
        "sidebar_enabled",
        getattr(current_settings, "sidebar_enabled", True),
    )
    raw_mode = update_data.get("sidebar_mode")
    if raw_mode is not None and str(raw_mode).strip().lower() not in SIDEBAR_MODE_VALUES:
        update_data["sidebar_mode"] = str(raw_mode).strip().lower()
        update_data["sidebar_enabled"] = bool(legacy_enabled)
        return
    mode = normalize_sidebar_mode(update_data.get("sidebar_mode"), bool(legacy_enabled))
    update_data["sidebar_mode"] = mode
    update_data["sidebar_enabled"] = mode != SIDEBAR_MODE_DISABLED


def _schema_fields_set(model: Any) -> set[str]:
    return set(getattr(model, "model_fields_set", None) or getattr(model, "__fields_set__", None) or set())


def backup_settings_snapshot(settings: models.GlobalSettings, *, reason: str = "settings_update", max_backups: int = 20) -> str | None:
    try:
        backup_dir = Path(base_dir) / "backups" / "settings"
        backup_dir.mkdir(parents=True, exist_ok=True)
        path = backup_dir / f"global_settings.{int(time.time() * 1000)}.{reason}.json"
        payload = {
            "created_at": time.time(),
            "reason": reason,
            "settings": _settings_to_dict(settings),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        snapshots = sorted(backup_dir.glob("global_settings.*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
        for old in snapshots[max_backups:]:
            old.unlink(missing_ok=True)
        return str(path)
    except Exception as exc:
        logger.warning("settings snapshot backup failed: %s", exc)
        return None


def current_boot_id() -> str:
    """Return a stable-enough boot identifier for crash/power-loss recovery decisions."""
    try:
        return str(int(psutil.boot_time()))
    except Exception:
        return f"pid-start:{os.getpid()}"


@db_retry_on_lock
def upsert_app_runtime_heartbeat(
    db: Session,
    *,
    app_instance_id: str,
    runtime_kind: str,
    timestamp: float | None = None,
    boot_id: str | None = None,
    shutdown: bool = False,
) -> models.AppRuntimeHeartbeat:
    now = float(timestamp or time.time())
    row = db.query(models.AppRuntimeHeartbeat).filter(models.AppRuntimeHeartbeat.id == 1).first()
    if row is None:
        row = models.AppRuntimeHeartbeat(id=1, started_at=now)
    if row.app_instance_id != app_instance_id:
        row.started_at = now
    row.app_instance_id = app_instance_id
    row.runtime_kind = runtime_kind
    row.boot_id = boot_id or current_boot_id()
    row.last_heartbeat_at = now
    if shutdown:
        row.last_shutdown_at = now
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def get_app_runtime_heartbeat(db: Session) -> models.AppRuntimeHeartbeat | None:
    return db.query(models.AppRuntimeHeartbeat).filter(models.AppRuntimeHeartbeat.id == 1).first()



def get_game_platform_links(db: Session):
    return db.query(models.GamePlatformLink).order_by(models.GamePlatformLink.updated_at.desc()).all()


def get_game_platform_link_by_id(db: Session, link_id: str):
    return db.query(models.GamePlatformLink).filter(models.GamePlatformLink.id == link_id).first()


@db_retry_on_lock
def create_game_platform_link(
    db: Session,
    link: schemas.GamePlatformLinkCreate,
    *,
    timestamp: float | None = None,
):
    link_data = _dump_schema(link)
    provided_id = link_data.pop("id", None)
    link_id = provided_id if provided_id else str(uuid.uuid4())
    now = float(timestamp or time.time())
    link_data["pc_process_id"] = str(link_data.get("pc_process_id") or "").strip()
    link_data["android_package_name"] = str(link_data.get("android_package_name") or "").strip()
    if not link_data["pc_process_id"]:
        raise ValueError("pc_process_id가 필요합니다.")
    if not link_data["android_package_name"]:
        raise ValueError("android_package_name이 필요합니다.")
    if not link_data.get("sync_strategy"):
        link_data["sync_strategy"] = "manual"
    db_link = models.GamePlatformLink(id=link_id, created_at=now, updated_at=now, **link_data)
    db.add(db_link)
    db.commit()
    db.refresh(db_link)
    return db_link


def get_active_mobile_game_sessions(db: Session):
    return (
        db.query(models.MobileGameSession)
        .filter(models.MobileGameSession.status == "active")
        .order_by(models.MobileGameSession.started_at.desc())
        .all()
    )


def get_mobile_game_session_by_id(db: Session, session_id: str):
    return db.query(models.MobileGameSession).filter(models.MobileGameSession.id == session_id).first()


@db_retry_on_lock
def start_mobile_game_session(
    db: Session,
    *,
    game_link_id: str,
    source: str = "manual",
    started_at: float | None = None,
    timestamp: float | None = None,
):
    link = get_game_platform_link_by_id(db, game_link_id)
    if link is None:
        raise ValueError("연결된 Android-PC game link를 찾을 수 없습니다.")
    now = float(timestamp or time.time())
    start_time = float(started_at or now)
    session = models.MobileGameSession(
        id=str(uuid.uuid4()),
        game_link_id=link.id,
        pc_process_id=link.pc_process_id,
        pc_display_name=link.pc_display_name,
        android_package_name=link.android_package_name,
        source=str(source or "manual"),
        status="active",
        started_at=start_time,
        created_at=now,
        updated_at=now,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


@db_retry_on_lock
def end_mobile_game_session(
    db: Session,
    *,
    session_id: str,
    ended_at: float | None = None,
    timestamp: float | None = None,
):
    session = get_mobile_game_session_by_id(db, session_id)
    if session is None or session.status != "active":
        return None
    now = float(timestamp or time.time())
    end_time = float(ended_at or now)
    session.ended_at = end_time
    session.duration_seconds = max(0.0, end_time - float(session.started_at))
    session.status = "ended"
    session.updated_at = now
    db.commit()
    db.refresh(session)
    return session


def get_daily_checkin_setting(db: Session, process_id: str):
    return (
        db.query(models.DailyCheckInSetting)
        .filter(models.DailyCheckInSetting.process_id == process_id)
        .first()
    )


def get_enabled_daily_checkin_settings(db: Session):
    return (
        db.query(models.DailyCheckInSetting)
        .filter(models.DailyCheckInSetting.enabled == True)
        .order_by(models.DailyCheckInSetting.updated_at.desc())
        .all()
    )


@db_retry_on_lock
def upsert_daily_checkin_setting(
    db: Session,
    *,
    process_id: str,
    process_name: str | None,
    user_preset_id: str | None,
    provider: str,
    game_id: str,
    game_name: str | None,
    enabled: bool | None = None,
    last_attempt_at: float | None = None,
    last_result: str | None = None,
    last_message: str | None = None,
    last_period_start: float | None = None,
    last_success_at: float | None = None,
    next_run_at: float | None = None,
    timestamp: float | None = None,
):
    now = float(time.time() if timestamp is None else timestamp)
    row = get_daily_checkin_setting(db, process_id)
    if row is None:
        row = models.DailyCheckInSetting(
            process_id=process_id,
            created_at=now,
            updated_at=now,
            provider=provider,
            game_id=game_id,
            enabled=bool(enabled) if enabled is not None else False,
        )
    row.process_name = process_name
    row.user_preset_id = user_preset_id
    row.provider = provider
    row.game_id = game_id
    row.game_name = game_name
    if enabled is not None:
        row.enabled = bool(enabled)
    if last_attempt_at is not None:
        row.last_attempt_at = float(last_attempt_at)
    if last_result is not None:
        row.last_result = last_result
    if last_message is not None:
        row.last_message = last_message
    if last_period_start is not None:
        row.last_period_start = float(last_period_start)
    if last_success_at is not None:
        row.last_success_at = float(last_success_at)
    if next_run_at is not None:
        row.next_run_at = float(next_run_at)
    row.updated_at = now
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@db_retry_on_lock
def create_daily_checkin_log(db: Session, log: schemas.DailyCheckInLogCreate):
    log_data = _dump_schema(log)
    if log_data.get("created_at") is None:
        log_data["created_at"] = time.time()
    row = models.DailyCheckInLog(**log_data)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def get_daily_checkin_logs(
    db: Session,
    *,
    process_id: str | None = None,
    game_id: str | None = None,
    limit: int = 50,
):
    query = db.query(models.DailyCheckInLog)
    if process_id:
        query = query.filter(models.DailyCheckInLog.process_id == process_id)
    if game_id:
        query = query.filter(models.DailyCheckInLog.game_id == game_id)
    return query.order_by(models.DailyCheckInLog.attempted_at.desc()).limit(max(1, min(int(limit), 200))).all()


def get_daily_checkin_logs_for_period(
    db: Session,
    *,
    process_id: str,
    game_id: str,
    period_start: float,
    period_end: float,
):
    return (
        db.query(models.DailyCheckInLog)
        .filter(models.DailyCheckInLog.process_id == process_id)
        .filter(models.DailyCheckInLog.game_id == game_id)
        .filter(models.DailyCheckInLog.period_start == float(period_start))
        .filter(models.DailyCheckInLog.period_end == float(period_end))
        .order_by(models.DailyCheckInLog.attempted_at.desc())
        .all()
    )


def get_provider_credential_health(db: Session, provider: str):
    return (
        db.query(models.ProviderCredentialHealth)
        .filter(models.ProviderCredentialHealth.provider == provider)
        .first()
    )


def get_provider_credential_health_rows(db: Session):
    return (
        db.query(models.ProviderCredentialHealth)
        .order_by(models.ProviderCredentialHealth.provider.asc())
        .all()
    )


@db_retry_on_lock
def upsert_provider_credential_health(
    db: Session,
    *,
    provider: str,
    status: str,
    reason: str | None = None,
    message: str | None = None,
    source: str | None = None,
    process_id: str | None = None,
    game_id: str | None = None,
    detected_at: float | None = None,
    timestamp: float | None = None,
):
    now = float(time.time() if timestamp is None else timestamp)
    observed_at = float(now if detected_at is None else detected_at)
    row = get_provider_credential_health(db, provider)
    if row is None:
        row = models.ProviderCredentialHealth(
            provider=provider,
            created_at=now,
            detected_at=observed_at,
            updated_at=now,
        )
    row.status = status or "unknown"
    row.reason = reason
    row.message = message
    row.source = source
    row.process_id = process_id
    row.game_id = game_id
    row.detected_at = observed_at
    row.updated_at = now
    db.add(row)
    db.commit()
    db.refresh(row)
    return row

# global setting management functions
@db_retry_on_lock
def get_settings(db: Session, *, commit_default: bool = True):
    """ GlobalSettings를 조회합니다. 없으면 기본값으로 생성하여 반환합니다. """
    db_settings = db.query(models.GlobalSettings).filter(models.GlobalSettings.id == 1).first()

    if not db_settings:
        print("기본 설정을 생성합니다.")
        # 기본 스키마로부터 딕셔너리를 만듭니다.
        default_data = _dump_schema(schemas.GlobalSettingsSchema())
        # id를 추가하고 DB 모델 객체를 생성합니다.
        db_settings = models.GlobalSettings(id=1, **default_data)

        db.add(db_settings)
        if commit_default:
            db.commit()
            db.refresh(db_settings)
        else:
            db.flush()

    return db_settings

@db_retry_on_lock
def update_settings(
    db: Session,
    settings: schemas.GlobalSettingsSchema,
    *,
    actor: str = "settings_full_update",
    operation_kind: str = "settings_update",
    allowed_fields: set[str] | None = None,
    override_token: str | None = None,
):
    db_settings = get_settings(db)
    if db_settings:
        update_data = _dump_schema(settings)
        # 일반 설정 화면의 이전 사본으로 전용 경로에서 바꾼 선택을 덮어쓰지 않는다.
        update_data.pop("gacha_history_targets", None)
        supplied_fields = _schema_fields_set(settings)
        # BGM 설정을 알지 못하는 구버전 요청은 저장된 선택을 덮지 않는다.
        if "media_auto_bgm" not in supplied_fields:
            update_data.pop("media_auto_bgm", None)
        if (
            supplied_fields
            and "sidebar_enabled" in supplied_fields
            and "sidebar_mode" not in supplied_fields
            and update_data.get("sidebar_enabled") is False
            and update_data.get("sidebar_mode") == "game"
        ):
            update_data["sidebar_mode"] = SIDEBAR_MODE_DISABLED
        _normalize_sidebar_settings_update(db_settings, update_data)
        allowed = set(allowed_fields) if allowed_fields is not None else beholder.allowed_settings_fields_for_actor(actor)
        changed = _changed_fields(db_settings, update_data)
        _validate_screenshot_directory_update(update_data, changed)
        operation = beholder.BeholderOperation(
            kind=operation_kind,
            actor=actor,
            allowed_tables={beholder.GLOBAL_SETTINGS_TABLE},
            allowed_columns={beholder.GLOBAL_SETTINGS_TABLE: allowed},
            evidence={
                "changed_fields": sorted(changed),
                "context": {"settings_id": 1},
                "proposed_values": {key: update_data.get(key) for key in sorted(changed)},
            },
            override_token=override_token,
        )
        beholder.guard_settings_update(db, db_settings, update_data, operation)
        if changed:
            _backup_settings_snapshot_or_raise(db_settings, reason=operation_kind)
        for key, value in update_data.items():
            if hasattr(db_settings, key):
                setattr(db_settings, key, value)
        db.commit()
        db.refresh(db_settings)
    return db_settings


@db_retry_on_lock
def patch_settings(
    db: Session,
    updates: dict[str, Any],
    *,
    actor: str,
    allowed_fields: set[str] | None = None,
    operation_kind: str = "settings_patch",
    override_token: str | None = None,
):
    db_settings = get_settings(db)
    update_data = {key: value for key, value in updates.items() if value is not None and hasattr(db_settings, key)}
    _normalize_sidebar_settings_update(db_settings, update_data)
    allowed = set(allowed_fields) if allowed_fields is not None else beholder.allowed_settings_fields_for_actor(actor)
    if "gacha_history_targets" not in allowed:
        update_data.pop("gacha_history_targets", None)
    changed = _changed_fields(db_settings, update_data)
    _validate_screenshot_directory_update(update_data, changed)
    operation = beholder.BeholderOperation(
        kind=operation_kind,
        actor=actor,
        allowed_tables={beholder.GLOBAL_SETTINGS_TABLE},
        allowed_columns={beholder.GLOBAL_SETTINGS_TABLE: allowed},
        evidence={
            "changed_fields": sorted(changed),
            "context": {"settings_id": 1},
            "proposed_values": {key: update_data.get(key) for key in sorted(changed)},
        },
        override_token=override_token,
    )
    beholder.guard_settings_update(db, db_settings, update_data, operation)
    if changed:
        _backup_settings_snapshot_or_raise(db_settings, reason=operation_kind)
    for key, value in update_data.items():
        setattr(db_settings, key, value)
    db.commit()
    db.refresh(db_settings)
    return db_settings


# process session management functions
@db_retry_on_lock
def create_session(
    db: Session,
    session: schemas.ProcessSessionCreate,
    *,
    operation_kind: str = "runtime_start",
    actor: str = "process_monitor",
    override_token: str | None = None,
):
    """새로운 프로세스 세션 시작 기록"""
    lease_token = getattr(session, "lease_token", None)
    if lease_token:
        with _session_idempotency_lock:
            existing = db.query(models.ProcessSession).filter(
                models.ProcessSession.lease_token == lease_token
            ).first()
            if existing is not None:
                return existing
            return _create_session_once(
                db,
                session,
                operation_kind=operation_kind,
                actor=actor,
                override_token=override_token,
            )
    return _create_session_once(
        db,
        session,
        operation_kind=operation_kind,
        actor=actor,
        override_token=override_token,
    )


def _create_session_once(
    db: Session,
    session: schemas.ProcessSessionCreate,
    *,
    operation_kind: str,
    actor: str,
    override_token: str | None,
):
    runtime_evidence = getattr(session, "runtime_evidence", None) or {}
    context = {
        **runtime_evidence,
        "process_id": session.process_id,
        "process_name": session.process_name,
        "requested_start_timestamp": session.start_timestamp,
        "requested_user_preset_id": getattr(session, "user_preset_id", None),
    }
    operation = beholder.BeholderOperation(
        kind=operation_kind,
        actor=actor,
        allowed_tables={beholder.PROCESS_SESSIONS_TABLE},
        allowed_columns={beholder.PROCESS_SESSIONS_TABLE: beholder.SESSION_FIELDS},
        evidence={
            "changed_fields": ["process_id", "process_name", "start_timestamp"],
            "context": context,
            "proposed_values": {
                "process_id": session.process_id,
                "process_name": session.process_name,
                "start_timestamp": session.start_timestamp,
                "user_preset_id": getattr(session, "user_preset_id", None),
            },
        },
        override_token=override_token,
    )
    beholder.guard_session_start(db, session, operation)
    session_data = session.dict()
    session_data.pop("runtime_evidence", None)
    session_data.setdefault("session_owner", actor)
    if not session_data.get("session_owner"):
        session_data["session_owner"] = actor
    session_data.setdefault("session_status", "open")
    session_data.setdefault("heartbeat_timestamp", session_data.get("start_timestamp"))
    db_session = models.ProcessSession(**session_data)
    db.add(db_session)
    db.commit()
    db.refresh(db_session)
    return db_session


@db_retry_on_lock
def end_session(
    db: Session,
    session_id: int,
    end_timestamp: float,
    stamina_at_end: Optional[int] = None,
    resource_percent_at_end: Optional[float] = None,
    *,
    operation_kind: str = "runtime_stop",
    actor: str = "process_monitor",
    close_reason: str = "process_exit",
    override_token: str | None = None,
):
    """프로세스 세션 종료 기록"""
    db_session = db.query(models.ProcessSession).filter(models.ProcessSession.id == session_id).first()
    if db_session:
        if db_session.end_timestamp is not None:
            same_end = abs(float(db_session.end_timestamp) - float(end_timestamp)) <= 0.001
            same_stamina = stamina_at_end is None or db_session.stamina_at_end == stamina_at_end
            same_resource = (
                resource_percent_at_end is None
                or db_session.resource_percent_at_end == resource_percent_at_end
            )
            if same_end and same_stamina and same_resource:
                return db_session
        changed_fields = ["end_timestamp", "session_duration", "session_status", "close_reason", "heartbeat_timestamp"]
        proposed_values = {
            "end_timestamp": end_timestamp,
            "session_duration": end_timestamp - db_session.start_timestamp,
            "session_status": "closed",
            "close_reason": close_reason,
            "heartbeat_timestamp": end_timestamp,
        }
        if stamina_at_end is not None:
            changed_fields.append("stamina_at_end")
            proposed_values["stamina_at_end"] = stamina_at_end
        if resource_percent_at_end is not None:
            changed_fields.append("resource_percent_at_end")
            proposed_values["resource_percent_at_end"] = resource_percent_at_end
        operation = beholder.BeholderOperation(
            kind=operation_kind,
            actor=actor,
            allowed_tables={beholder.PROCESS_SESSIONS_TABLE, beholder.MANAGED_PROCESSES_TABLE},
            allowed_columns={beholder.PROCESS_SESSIONS_TABLE: beholder.SESSION_FIELDS},
            evidence={
                "changed_fields": changed_fields,
                "context": {"session_id": session_id, "process_id": db_session.process_id, "process_name": db_session.process_name},
                "proposed_values": proposed_values,
            },
            override_token=override_token,
        )
        beholder.guard_session_end(db, db_session, end_timestamp, operation)
        if stamina_at_end is not None:
            beholder.guard_process_session_update(db, db_session, {"stamina_at_end"}, operation)
        if resource_percent_at_end is not None:
            beholder.guard_process_session_update(db, db_session, {"resource_percent_at_end"}, operation)
        _backup_model_snapshot_or_raise(db_session, table=beholder.PROCESS_SESSIONS_TABLE, reason=operation_kind)
        db_session.end_timestamp = end_timestamp
        db_session.session_duration = end_timestamp - db_session.start_timestamp
        db_session.session_status = "closed"
        db_session.close_reason = close_reason
        db_session.heartbeat_timestamp = end_timestamp
        if stamina_at_end is not None:
            db_session.stamina_at_end = stamina_at_end
        if resource_percent_at_end is not None:
            db_session.resource_percent_at_end = resource_percent_at_end
        db.commit()
        db.refresh(db_session)
    return db_session


def get_active_session_by_process_id(db: Session, process_id: str):
    """특정 프로세스의 활성 세션 조회 (end_timestamp가 NULL인 세션)"""
    return db.query(models.ProcessSession).filter(
        models.ProcessSession.process_id == process_id,
        models.ProcessSession.end_timestamp == None
    ).first()


def get_sessions_by_process_id(db: Session, process_id: str, skip: int = 0, limit: int = 100):
    """특정 프로세스의 모든 세션 조회"""
    return db.query(models.ProcessSession).filter(
        models.ProcessSession.process_id == process_id
    ).order_by(models.ProcessSession.start_timestamp.desc()).offset(skip).limit(limit).all()


def get_all_sessions(db: Session, skip: int = 0, limit: int = 100):
    """모든 세션 조회"""
    return db.query(models.ProcessSession).order_by(
        models.ProcessSession.start_timestamp.desc()
    ).offset(skip).limit(limit).all()


def get_last_session(db: Session, process_id: str):
    """특정 프로세스의 가장 최근 완료된 세션을 반환합니다."""
    return db.query(models.ProcessSession).filter(
        models.ProcessSession.process_id == process_id,
        models.ProcessSession.end_timestamp != None
    ).order_by(models.ProcessSession.end_timestamp.desc()).first()


@db_retry_on_lock
def apply_session_resource_observation(db: Session, observation, *, validate_observation=None) -> dict:
    """API가 직접 실행한 관측만 그 관측에 고정된 종료 세션에 적용한다."""
    from src.core.resource_observation import ResourceObservation

    if not isinstance(observation, ResourceObservation):
        raise ValueError("세션 보정에는 실제 제공자 관측이 필요합니다.")
    if validate_observation is not None:
        validate_observation(db)
    db_session = db.query(models.ProcessSession).filter(models.ProcessSession.id == observation.session_id).first()
    process = get_process_by_id(db, observation.process_id)
    values = observation.session_values(process, db_session)
    operation_kind = "resource_observation_session_correction"
    operation = beholder.BeholderOperation(
        kind=operation_kind,
        actor="resource_observation",
        allowed_tables={beholder.PROCESS_SESSIONS_TABLE},
        allowed_columns={beholder.PROCESS_SESSIONS_TABLE: set(values)},
        evidence={
            "changed_fields": sorted(values),
            "context": {"session_id": observation.session_id, "process_id": observation.process_id},
            "proposed_values": values,
        },
    )
    beholder.guard_process_session_update(db, db_session, set(values), operation, observation=observation)
    changed = any(getattr(db_session, key) != value for key, value in values.items())
    if changed:
        _backup_model_snapshot_or_raise(db_session, table=beholder.PROCESS_SESSIONS_TABLE, reason=operation_kind)
        for key, value in values.items():
            setattr(db_session, key, value)
        db.commit()
        db.refresh(db_session)
    return values


@db_retry_on_lock
def mark_shortcut_opened(
    db: Session,
    shortcut_id: str,
    opened_at: float,
    *,
    actor: str = "web_shortcut_runtime",
    operation_kind: str = "shortcut_opened",
    override_token: str | None = None,
):
    shortcut = get_shortcut_by_id(db, shortcut_id)
    if not shortcut:
        return None
    if shortcut.refresh_time_str:
        _guard_write(
            db,
            table=beholder.WEB_SHORTCUTS_TABLE,
            columns={"last_reset_timestamp"},
            actor=actor,
            operation_kind=operation_kind,
            allowed_fields={"last_reset_timestamp"},
            context={"shortcut_id": shortcut_id, "shortcut_name": shortcut.name},
            override_token=override_token,
            proposed_values={"last_reset_timestamp": opened_at},
        )
        _backup_model_snapshot_or_raise(shortcut, table=beholder.WEB_SHORTCUTS_TABLE, reason=operation_kind)
        shortcut.last_reset_timestamp = opened_at
        db.add(shortcut)
        db.commit()
        db.refresh(shortcut)
    return shortcut
