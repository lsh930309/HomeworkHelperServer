import ast
from contextlib import closing
import logging
import multiprocessing
import os
from pathlib import Path
import sqlite3
import sys
import threading
from types import SimpleNamespace

import pytest
import requests
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src.api.client import ApiClient
from src.api.runtime_config import (
    dashboard_url,
    gui_health_url,
    resolve_api_port,
    resolve_local_api_base_url,
)


def test_runtime_config_uses_dynamic_local_port(monkeypatch):
    monkeypatch.setenv("HH_API_PORT", "43210")

    assert resolve_api_port() == 43210
    assert resolve_local_api_base_url() == "http://127.0.0.1:43210"
    assert dashboard_url() == "http://127.0.0.1:43210/dashboard"
    assert gui_health_url() == "http://127.0.0.1:43210/api/gui/health"


def test_runtime_config_falls_back_to_stable_default_for_invalid_port(monkeypatch):
    monkeypatch.setenv("HH_API_PORT", "not-a-port")

    assert resolve_api_port() == 8000
    assert resolve_local_api_base_url() == "http://127.0.0.1:8000"


def test_api_client_records_initial_connection_failures(monkeypatch):
    def fail_get(*_args, **_kwargs):
        raise requests.ConnectionError("backend unavailable")

    monkeypatch.setattr(requests.Session, "request", fail_get)

    client = ApiClient(base_url="http://127.0.0.1:65500")

    assert client.managed_processes == []
    assert client.web_shortcuts == []
    assert client.last_connection_error is not None
    assert "backend unavailable" in client.last_connection_error
    assert len(client.initial_load_errors) == 3


def test_startup_defers_api_server_start_until_primary_instance():
    source = Path("homework_helper.pyw").read_text(encoding="utf-8")
    main_tail = source[source.index('if __name__ == "__main__":') :]

    assert "def start_primary_application(instance_manager: SingleInstanceApplication):" in main_tail
    assert "main_app_start_callback=start_primary_application" in main_tail
    assert main_tail.index("def start_primary_application") < main_tail.index("run_with_single_instance_check")
    assert main_tail.index("if not start_api_server():") < main_tail.index("start_main_application(instance_manager, gfl2_runtime)")


@pytest.fixture
def launcher(isolate_gacha_db, monkeypatch, tmp_path):
    """임시 DB에서 부모의 자식 생성과 서버의 주소 결정까지만 실행한다."""
    from src.api import beholder_routes
    from src.data import database
    from src.data.database_coordination import create_database_coordinator

    path = tmp_path / "app_data.db"
    engine = create_engine(f"sqlite:///{path}", poolclass=NullPool)
    event.listen(engine, "connect", database.set_sqlite_pragma)
    coordinator = create_database_coordinator(tmp_path)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine, binds=isolate_gacha_db(tmp_path)))
    monkeypatch.setattr(database, "db_path", str(path))
    monkeypatch.setattr(database, "base_dir", str(tmp_path))
    monkeypatch.setattr(beholder_routes, "database_coordinator", coordinator)
    monkeypatch.delenv("HH_API_HOST", raising=False)

    source = Path("homework_helper.pyw").read_text(encoding="utf-8")
    functions = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
    # GUI·소켓·프로세스 감시 없이 실제 초기화와 바인딩 호출 순서를 유지한다.
    body = functions["run_server_main"].body
    first = next(i for i, n in enumerate(body) if isinstance(n, ast.ImportFrom) and n.module == "src.data")
    last = next(i for i, n in enumerate(body) if isinstance(n, ast.Assign) and
                any(isinstance(t, ast.Name) and t.id == "api_host" for t in n.targets))
    startup = compile(ast.Module(body[first:last + 1], type_ignores=[]), "homework_helper.pyw", "exec")
    names = {"start_api_server", "ensure_process_table_schema", "_is_loopback_api_host"}
    nodes = [node for name, node in functions.items() if name in names]
    ns = dict(os=os, sys=sys, logger=logging.getLogger("DBServer"), run_server_main=object(),
              threading=threading, text=text, server_mutex=None,
              pid_file=tmp_path / "db_server.pid", metadata_file=tmp_path / "db_server_meta.json",
              is_server_running=lambda: False, _read_server_metadata_file=lambda: None,
              wait_for_server_ready=lambda: True)
    exec(compile(ast.Module(nodes, type_ignores=[]), "homework_helper.pyw", "exec"), ns)

    def bind(parent_pid=123):
        child = dict(ns, parent_process_id=parent_pid)
        exec(startup, child)
        return child["api_host"]

    try:
        yield SimpleNamespace(start=ns["start_api_server"], bind=bind, coordinator=coordinator, path=path)
    finally:
        engine.dispose()


def test_gui_upgrade_preserves_settings_and_history_before_first_bind(launcher, monkeypatch, tmp_path):
    from src.data import database, models

    database.Base.metadata.create_all(database.engine)
    with database.SessionLocal.begin() as db:
        db.add(models.GlobalSettings(id=1, theme="dark", remote_server_mode_enabled=True))
    with database.engine.begin() as conn:
        models.GachaHistory.__table__.create(conn)
        conn.execute(models.GachaHistory.__table__.insert().values(
            game="zzz", server="asia", uid="001", source_key="42", position=1, record={"item_id": "007"}
        ))
        conn.exec_driver_sql("ALTER TABLE global_settings DROP COLUMN gacha_history_targets")
    monkeypatch.setenv("HH_API_HOST", "127.0.0.1")
    starts, connections = [], []
    monkeypatch.setattr(multiprocessing, "Event", object)
    monkeypatch.setattr(multiprocessing, "Process", lambda **kw: SimpleNamespace(
        pid=321, start=lambda: starts.append(os.environ.get("HH_API_HOST"))))
    event.listen(database.engine, "connect", lambda *_: connections.append(True))
    event.listen(database.gacha_engine, "connect", lambda *_: connections.append(True))
    assert launcher.start()
    assert starts == ["127.0.0.1"]
    assert not connections
    calls = []
    prepare = database.prepare_database_startup

    def observe_startup(*args):
        result = prepare(*args)
        if result:
            calls.append("ready")
        return result

    @event.listens_for(database.engine, "before_cursor_execute")
    def observe_settings(conn, cursor, statement, *args):
        if "FROM global_settings" in statement:
            calls.append("read")
            assert "remote_server_mode_enabled" in statement and "gacha_history_targets" not in statement

    monkeypatch.setattr(database, "prepare_database_startup", observe_startup)
    assert launcher.bind() == "0.0.0.0"
    assert calls == ["ready", "read"]
    backup = tmp_path / "backups" / "app_data.backup.1.db"
    with closing(sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)) as db:
        assert "gacha_history_targets" not in {r[1] for r in db.execute("PRAGMA table_info(global_settings)")}
        assert db.execute("SELECT theme, remote_server_mode_enabled FROM global_settings").fetchall() == [("dark", 1)]
        assert db.execute("SELECT source_key FROM gacha_history").fetchall() == [("42",)]
    assert launcher.bind() == "0.0.0.0"
    assert calls == ["ready", "read", "ready", "read"]
    event.remove(database.engine, "before_cursor_execute", observe_settings)
    assert os.environ["HH_API_HOST"] == "127.0.0.1"
    with database.SessionLocal() as db:
        settings = db.query(models.GlobalSettings).one()
        assert (settings.theme, settings.remote_server_mode_enabled, settings.gacha_history_targets) == ("dark", True, {})
        assert db.query(models.GachaHistory).one().record == {"item_id": "007"}


@pytest.mark.parametrize("parent, explicit, remote, expected", [
    (123, None, None, "127.0.0.1"),
    (123, "::1", False, "::1"),
    (123, "localhost", True, "0.0.0.0"),
    (123, "192.0.2.1", True, "192.0.2.1"),
    (None, "127.0.0.1", True, "127.0.0.1"),
    (None, "192.0.2.1", False, "192.0.2.1"),
    (None, None, True, "0.0.0.0"),
])
def test_bind_precedence_without_creating_settings(launcher, monkeypatch, parent, explicit, remote, expected):
    from src.data import database, models

    if remote is not None:
        database.Base.metadata.create_all(database.engine)
        with database.SessionLocal.begin() as db:
            db.add(models.GlobalSettings(id=1, remote_server_mode_enabled=remote))
    if explicit:
        monkeypatch.setenv("HH_API_HOST", explicit)
    assert launcher.bind(parent) == expected
    assert launcher.coordinator.snapshot().mode == "normal"
    with database.SessionLocal() as db:
        assert db.query(models.GlobalSettings).count() == int(remote is not None)


@pytest.mark.parametrize("failure", ["corrupt", "schema"])
def test_failed_startup_disables_remote_bind_and_settings_reads(launcher, monkeypatch, failure):
    from src.data import database

    if failure == "corrupt":
        launcher.path.write_bytes(b"broken database header")
    else:
        @event.listens_for(database.engine, "before_cursor_execute")
        def fail_auxiliary_schema(conn, cursor, statement, *args):
            if "ADD COLUMN sidebar_auto_hide_sec " in statement:
                raise sqlite3.OperationalError("schema write failed")

    monkeypatch.setattr(database, "SessionLocal", lambda: pytest.fail("준비 실패 후 설정 조회"))
    monkeypatch.setenv("HH_API_HOST", "0.0.0.0")
    assert launcher.bind() == "127.0.0.1"
    assert launcher.coordinator.snapshot().mode == "faulted"
    monkeypatch.delenv("HH_API_HOST")
    assert launcher.bind() == "127.0.0.1"


def test_backup_failure_stops_server_before_binding_without_faulting_healthy_db(launcher, monkeypatch, tmp_path):
    from src.data import database

    database.Base.metadata.create_all(database.engine)
    lifecycle_files = (tmp_path / "db_server.pid", tmp_path / "db_server_meta.json")
    for path in lifecycle_files:
        path.touch()
    monkeypatch.setattr(database, "backup_database", lambda: False)
    monkeypatch.setattr(database.engine, "connect", lambda: pytest.fail("백업 실패 후 DB 접근"))
    monkeypatch.setenv("HH_API_HOST", "0.0.0.0")
    with pytest.raises(SystemExit) as stopped:
        launcher.bind()
    assert stopped.value.code == 1
    assert launcher.coordinator.snapshot().mode == "normal"
    assert not any(path.exists() for path in lifecycle_files)


def test_gui_health_endpoint_contract_is_present():
    source = Path("homework_helper.pyw").read_text(encoding="utf-8")

    assert '@app.middleware("http")' in source
    assert "slow_api_request method=%s path=%s status=%s duration_ms=%.1f pid=%s thread=%s" in source
    assert '@app.get("/api/gui/ping")' in source
    assert "app.add_exception_handler(DatabaseAccessUnavailable, database_access_exception_handler)" in source
    assert '"server_time": time.time()' in source
    assert '@app.get("/api/gui/health")' in source
    assert '"db_ready": db_ready' in source
    assert '"bind_host": api_host' in source
    assert '"remote_exposed": remote_exposed' in source
    assert '"db_probe_ms": round(db_probe_ms, 2)' in source
    assert '"dashboard_static_ready": dashboard_static["ready"]' in source
    assert '"static_probe_ms": round(static_probe_ms, 2)' in source
    assert '"total_ms": round((time.perf_counter() - started_at) * 1000, 2)' in source
    assert '"release_id"' not in source[source.index('@app.get("/api/gui/ping")') : source.index("import uvicorn")]
    assert '"git_sha"' not in source[source.index('@app.get("/api/gui/ping")') : source.index("import uvicorn")]


def test_sqlite_engine_uses_short_lived_connections_for_host_stability():
    source = Path("src/data/database.py").read_text(encoding="utf-8")

    assert "from sqlalchemy.pool import NullPool" in source
    assert "poolclass=NullPool" in source
    assert '"timeout": 5' in source
    assert "pooled SQLite connection" in source


def test_api_server_lifecycle_recovers_only_identified_api_processes():
    source = Path("homework_helper.pyw").read_text(encoding="utf-8")
    start_source = source[source.index("def start_api_server()") : source.index("def run_server_main(")]
    stop_source = source[source.index("def stop_api_server(") : source.index("def ensure_process_table_schema(")]

    assert "API_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 5.0" in source
    assert "def _process_looks_like_homework_api_server" in source
    assert "def _find_api_listener_pids" in source
    assert "def _terminate_existing_api_server" in source
    assert "_terminate_existing_api_server(timeout=API_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS)" in start_source
    assert "HomeworkHelper API 서버로 확인되지 않아 종료하지 않습니다." in source
    assert "API 포트를 점유한 프로세스를 HomeworkHelper API 서버로 확인할 수 없어" in start_source
    assert "api_server_shutdown_event = multiprocessing.Event()" in start_source
    assert "daemon=False" in start_source
    assert "process.terminate()" in stop_source
    assert "process.kill()" in stop_source
    assert "_server_pid_file_path()" in stop_source
    assert "_server_metadata_file_path()" in stop_source


def _load_stop_api_server_contract():
    source = Path("homework_helper.pyw").read_text(encoding="utf-8")
    tree = ast.parse(source)
    selected_nodes = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            target_names = {target.id for target in node.targets if isinstance(target, ast.Name)}
            if target_names & {
                "API_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS",
                "api_server_process",
                "api_server_shutdown_event",
            }:
                selected_nodes.append(node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "stop_api_server":
            selected_nodes.append(node)
    module = ast.fix_missing_locations(ast.Module(body=selected_nodes, type_ignores=[]))
    namespace = {}
    exec(compile(module, "homework_helper.pyw", "exec"), namespace)
    return namespace


def test_stop_api_server_sets_event_and_clears_owned_child():
    namespace = _load_stop_api_server_contract()
    namespace["_server_pid_file_path"] = lambda: "server.pid"
    namespace["_server_metadata_file_path"] = lambda: "server.json"

    class FakeOs:
        @staticmethod
        def remove(_path):
            raise FileNotFoundError

    namespace["os"] = FakeOs()

    class FakeEvent:
        def __init__(self):
            self.set_count = 0

        def set(self):
            self.set_count += 1

    class FakeProcess:
        pid = 43210

        def __init__(self):
            self.alive = True
            self.join_timeouts = []
            self.terminate_count = 0
            self.kill_count = 0

        def is_alive(self):
            return self.alive

        def join(self, timeout):
            self.join_timeouts.append(timeout)
            if self.terminate_count:
                self.alive = False

        def terminate(self):
            self.terminate_count += 1

        def kill(self):
            self.kill_count += 1
            self.alive = False

    event = FakeEvent()
    process = FakeProcess()
    namespace["api_server_shutdown_event"] = event
    namespace["api_server_process"] = process

    assert namespace["stop_api_server"]() is True
    assert event.set_count == 1
    assert process.terminate_count == 1
    assert process.kill_count == 0
    assert process.join_timeouts == [5.0, 5.0]
    assert namespace["api_server_process"] is None
    assert namespace["api_server_shutdown_event"] is None
