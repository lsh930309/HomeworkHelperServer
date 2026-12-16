"""가챠 기록 파일의 이전과 두 종류의 백업 복원을 합성 자료로 검증한다."""
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from test_gacha_history_storage import (
    WUWA, ZZZ, assert_existing_data, client, pulls, records, save, seed_existing_data, signals,
)


BACKUPS = "/api/beholder/backups"
RESTORE = BACKUPS + "/restore"
HOST = {"slot": 1}
HISTORY = {"slot": 1, "target": "gacha"}


def restart():
    from src.api import beholder_routes
    from src.data import database

    database.engine.dispose()
    database.gacha_engine.dispose()
    return database.prepare_database_startup(beholder_routes.database_coordinator)


def raw_rows(path):
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            "SELECT id, game, server, uid, source_key, position, record FROM gacha_history ORDER BY id"
        ).fetchall()


def add_legacy_rows(path, rows):
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TABLE gacha_history (
            id INTEGER PRIMARY KEY, game TEXT NOT NULL, server TEXT NOT NULL, uid TEXT NOT NULL,
            source_key TEXT NOT NULL, position INTEGER NOT NULL, record JSON NOT NULL
        )""")
        db.execute("CREATE UNIQUE INDEX ix_gacha_history_pull ON gacha_history(game,server,uid,source_key,position)")
        db.executemany("INSERT INTO gacha_history VALUES (?,?,?,?,?,?,?)", rows)
        db.commit()


def test_upgrade_preserves_all_rows_and_backups_across_retry(client, tmp_path, monkeypatch):
    from src.data import database

    seed_existing_data()
    save(client, WUWA, pulls(), 10)
    save(client, ZZZ, signals("0001", "0002"), 2)
    original = raw_rows(database.gacha_db_path)
    backups = tmp_path / "backups"
    # 최초 이전 직전의 단일 파일 상태를 합성한다.
    add_legacy_rows(database.db_path, original)
    Path(database.gacha_db_path).unlink()
    (backups / "gacha_history.backup.1.db").unlink()
    backup = database.backup_database
    with monkeypatch.context() as failed:
        failed.setattr(database, "backup_database", lambda *, gacha=False: False if gacha else backup())
        assert not restart()
    assert raw_rows(database.db_path) == original
    assert raw_rows(backups / "app_data.backup.1.db") == original
    assert restart()
    assert raw_rows(database.gacha_db_path) == raw_rows(backups / "gacha_history.backup.1.db") == original
    with closing(sqlite3.connect(database.db_path)) as db:
        assert not db.execute("SELECT name FROM sqlite_master WHERE name = 'gacha_history'").fetchall()
    assert restart()
    save(client, WUWA, pulls(), 0)
    assert raw_rows(database.gacha_db_path) == original
    assert_existing_data()


def test_conflicting_preexisting_history_does_not_overwrite_either_copy(client):
    from src.data import database

    save(client, ZZZ, signals("01"), 1)
    current = raw_rows(database.gacha_db_path)
    legacy = [(*current[0][:-1], '{"item_id":"other"}')]
    add_legacy_rows(database.db_path, legacy)
    assert not restart()
    assert raw_rows(database.gacha_db_path) == current
    assert raw_rows(database.db_path) == legacy


@pytest.mark.parametrize("legacy", [True, False])
def test_host_restore_leaves_new_history_untouched_after_restart(client, tmp_path, legacy):
    from src.data import database

    seed_existing_data()
    save(client, WUWA, pulls(), 10)
    assert restart()
    if legacy:
        add_legacy_rows(tmp_path / "backups" / "app_data.backup.1.db",
                        [(1, "zzz", "asia", "001", "legacy-only", 0, '{"item_id":"old"}')])
    with database.engine.begin() as db:
        db.exec_driver_sql("UPDATE global_settings SET theme='light'")
    save(client, ZZZ, signals("0001"), 1)
    original = raw_rows(database.gacha_db_path)
    assert client.post(RESTORE + "-preview", json=HOST).status_code == 200
    assert client.post(RESTORE, json=HOST).json()["ok"]
    assert raw_rows(database.gacha_db_path) == original
    assert restart()
    assert raw_rows(database.gacha_db_path) == original
    assert_existing_data()


def test_first_host_recovery_migrates_only_surviving_legacy_archive(client, tmp_path):
    from src.data import database

    seed_existing_data()
    save(client, WUWA, pulls(), 10)
    history = Path(database.gacha_db_path)
    expected = raw_rows(history)
    backups = tmp_path / "backups"
    assert database.backup_database()
    add_legacy_rows(backups / "app_data.backup.1.db", expected)
    # 분리 기능이 없던 시기의 장애를 재현한다. 호스트 백업만이 온전한 이력을 갖는다.
    history.unlink()
    (backups / "gacha_history.backup.1.db").unlink()
    Path(database.db_path).write_bytes(b"corrupt host")
    assert not restart()
    assert client.post(RESTORE, json=HISTORY).status_code == 409
    assert client.post(RESTORE, json=HOST).json()["ok"]
    assert restart()
    assert raw_rows(history) == raw_rows(backups / "gacha_history.backup.1.db") == expected
    assert len(records(client, WUWA)) == 10
    assert_existing_data()


def test_history_restore_only_rewinds_pulls_and_displays_the_correct_slot(client):
    from src.data import database

    save(client, WUWA, pulls(), 10)
    assert restart()
    seed_existing_data()
    save(client, ZZZ, signals("11"), 1)
    host_bytes = Path(database.db_path).read_bytes()
    listing = client.get(BACKUPS).json()
    assert listing["backups"][0]["slot"] == listing["gacha_backups"][0]["slot"] == 1
    preview = client.post(RESTORE + "-preview", json=HISTORY).json()
    assert preview["backup"]["summary"]["table_counts"]["gacha_history"] == 10
    assert preview["current"]["table_counts"]["gacha_history"] == 11
    assert client.post(RESTORE, json=HISTORY).json()["ok"]
    assert Path(database.db_path).read_bytes() == host_bytes
    assert restart()
    assert len(records(client, WUWA)) == 10
    assert not records(client, ZZZ)
    assert_existing_data()


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_failed_history_startup_only_accepts_history_recovery(client, tmp_path, damage):
    from src.api import beholder_routes
    from src.data import database

    seed_existing_data()
    save(client, WUWA, pulls(), 10)
    assert restart()
    existing = raw_rows(database.gacha_db_path)
    path = Path(database.gacha_db_path)
    if damage == "missing":
        path.unlink()
    else:
        path.write_bytes(b"corrupt history")
    before = Path(database.db_path).read_bytes()
    backups = {f: f.read_bytes() for f in (tmp_path / "backups").glob("*.db")}
    assert not restart()
    coordinator = beholder_routes.database_coordinator
    assert coordinator.snapshot().mode == "faulted"
    current = client.get(BACKUPS).json()
    assert not current["backups"] and current["gacha_backups"]
    for endpoint in (RESTORE + "-preview", RESTORE):
        assert client.post(endpoint, json=HOST).status_code == 409
    assert coordinator.snapshot().mode == "faulted"
    assert {f: f.read_bytes() for f in (tmp_path / "backups").glob("*.db")} == backups
    assert client.post(RESTORE + "-preview", json=HISTORY).status_code == 200
    restored = client.post(RESTORE, json=HISTORY)
    assert restored.status_code == 200 and restored.json()["ok"]
    if damage == "corrupt":
        assert Path(restored.json()["previous_snapshot"]).read_bytes() == b"corrupt history"
    assert Path(database.db_path).read_bytes() == before
    assert coordinator.snapshot().mode == "normal"
    assert restart()
    assert raw_rows(path) == existing
    assert_existing_data()


def test_swapped_backup_files_cannot_replace_either_live_database(client, tmp_path):
    from src.data import database

    seed_existing_data()
    save(client, ZZZ, signals("01"), 1)
    assert restart()
    backups = tmp_path / "backups"
    host, history = backups / "app_data.backup.1.db", backups / "gacha_history.backup.1.db"
    host_bytes, history_bytes = host.read_bytes(), history.read_bytes()
    host.write_bytes(history_bytes)
    history.write_bytes(host_bytes)
    paths = (Path(database.db_path), Path(database.gacha_db_path))
    previous = [p.read_bytes() for p in paths]
    for target in (HOST, HISTORY):
        for endpoint in (RESTORE + "-preview", RESTORE):
            assert client.post(endpoint, json=target).status_code == 422
    assert [p.read_bytes() for p in paths] == previous
