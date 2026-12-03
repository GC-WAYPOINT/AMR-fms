"""업무 DB(fms.db) — 스키마 생성, 재시작 복원(NFR-06), 제약 조건, 트랜잭션, 동시 쓰기 (INF-01)."""
from __future__ import annotations

import dataclasses
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

import fms_server.main as main
from fms_server.appdb import DB_NAME, SCHEMA_PATH, SCHEMA_VERSION, AppDb, AppDbError

TABLES = {
    "user", "roadmap_node", "roadmap_edge", "roadmap_metadata", "experiment_scenario", "experiment_run", "experiment_metric",
    "tuning_study", "item", "mission", "container", "job_dependency", "inventory_log", "assignment_log",
    "order_log", "strategy_config", "ai_dataset", "ai_training_run", "ai_model", "ai_prediction_log",
    "copilot_log",
}


@pytest.fixture
def db(tmp_path):
    d = AppDb(tmp_path)
    yield d
    d.close()


def _tables(conn) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    return {r[0] for r in rows}


def _dump(path) -> dict[str, list[tuple]]:
    """모든 테이블의 모든 행 (복원 비교용). 별도 연결로 읽어 AppDb 캐시와 무관하게 파일 내용을 본다."""
    conn = sqlite3.connect(path)
    try:
        return {t: conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid').fetchall() for t in sorted(_tables(conn))}
    finally:
        conn.close()


def _seed(db: AppDb) -> None:
    """대표 테이블에 서로 참조하는 행을 넣는다."""
    with db.transaction() as c:
        c.execute("INSERT INTO user (login_id, password_hash, name, role) VALUES ('op1', 'h', '운영자', 'OPERATOR')")
        c.execute("INSERT INTO item (item_code, name) VALUES ('BOLT-M6', '볼트')")
        c.execute("INSERT INTO mission (site_id, map_id, mission_type, item_id, station_location_id, status, requested_by)"
                  " VALUES ('hq', 'map-uuid', 'SUPPLY', 1, 'ST-1', 'PENDING', 1)")
        c.execute("INSERT INTO container (container_id, site_id, item_id, qty, status, location_id, reserved_mission_id)"
                  " VALUES ('C-001', 'hq', 1, 10, 'STORED', 'RACK-A1', 1)")
        c.execute("INSERT INTO inventory_log (container_id, event, to_place, job_id, user_id)"
                  " VALUES ('C-001', 'REGISTER', 'RACK-A1', 'hq-J0001', 1)")
        c.execute("INSERT INTO job_dependency (job_id, pre_job_id) VALUES ('hq-J0002', 'hq-J0001')")
        c.execute("INSERT INTO strategy_config (site_id, allocator, is_active, updated_by) VALUES ('hq', 'COST', 1, 1)")
        c.executemany("INSERT INTO roadmap_node (map_id, map_version, node_id, x, y, node_type, source)"
                      " VALUES ('map-uuid', 'abc123def456', ?, ?, 0, 'JUNCTION', 'AUTO')", [("n1", 0.0), ("n2", 1.5)])
        c.execute("INSERT INTO roadmap_edge (map_id, map_version, edge_id, from_node, to_node, length, width, direction, source)"
                  " VALUES ('map-uuid', 'abc123def456', 'e1', 'n1', 'n2', 1.5, 1.0, 'BIDIRECTIONAL', 'AUTO')")


# -- 스키마 생성 ---------------------------------------------------------------

def test_creates_all_tables_in_data_root(tmp_path):
    db = AppDb(tmp_path)
    db.close()
    path = tmp_path / DB_NAME
    assert path.is_file()
    conn = sqlite3.connect(path)
    try:
        assert _tables(conn) == TABLES
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()


def test_schema_file_is_the_source(db):
    # Data.sql 의 CREATE TABLE 개수와 실제 테이블이 일치하고, 시드 INSERT 는 없다
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    assert sql.count("CREATE TABLE IF NOT EXISTS ") == len(TABLES)
    statements = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    assert "INSERT" not in statements.upper()
    assert db.query("SELECT count(*) FROM user")[0][0] == 0


def test_foreign_keys_on_for_connection(db):
    assert db.query("PRAGMA foreign_keys")[0][0] == 1


def test_reopen_is_idempotent(tmp_path):
    for _ in range(3):
        AppDb(tmp_path).close()
    conn = sqlite3.connect(tmp_path / DB_NAME)
    try:
        assert _tables(conn) == TABLES
    finally:
        conn.close()


# -- 재시작 복원 (NFR-06) ------------------------------------------------------

def test_restore_after_reopen(tmp_path):
    db = AppDb(tmp_path)
    _seed(db)
    db.close()
    before = _dump(tmp_path / DB_NAME)
    assert sum(len(rows) for rows in before.values()) == 10

    db = AppDb(tmp_path)   # 다시 열면서 Data.sql 을 또 실행해도 데이터는 그대로
    db.close()
    assert _dump(tmp_path / DB_NAME) == before


def test_restore_without_clean_close(tmp_path):
    # 프로세스가 close 없이 죽은 경우: commit 된 것은 다음에 열 때 남아 있다 (WAL)
    db = AppDb(tmp_path)
    _seed(db)
    with db.transaction() as c:
        c.execute("INSERT INTO item (item_code, name) VALUES ('NUT-M6', '너트')")
    # close() 를 부르지 않는다
    again = AppDb(tmp_path)
    try:
        codes = [r["item_code"] for r in again.query("SELECT item_code FROM item ORDER BY item_id")]
        assert codes == ["BOLT-M6", "NUT-M6"]
        assert tuple(again.query("SELECT site_id, status FROM mission")[0]) == ("hq", "PENDING")
    finally:
        again.close()
        db.close()


def test_restore_across_server_restart(tmp_path, monkeypatch):
    """서버(lifespan)를 내렸다 올려도 app.state.db 의 데이터가 남는다."""
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, data_root=str(tmp_path)))
    with TestClient(main.app):
        db = main.app.state.db
        assert db.path == tmp_path / DB_NAME
        assert main.app.state.job_coordinator.traffic.app_db is db
        _seed(db)
    with pytest.raises(AppDbError):   # 종료 때 닫힌다
        db.query("SELECT 1")

    with TestClient(main.app):
        db = main.app.state.db
        assert tuple(db.query("SELECT login_id, role FROM user")[0]) == ("op1", "OPERATOR")
        assert tuple(db.query("SELECT container_id, location_id, qty FROM container")[0]) == ("C-001", "RACK-A1", 10)
        assert len(db.query("SELECT * FROM roadmap_edge")) == 1


# -- 식별자 형식 (현재 코드에 맞춘 변경) ---------------------------------------

def test_job_and_location_ids_stay_text(db):
    with db.transaction() as c:
        c.execute("INSERT INTO job_dependency (job_id, pre_job_id) VALUES ('hq-J0012', '0007')")
        c.execute("INSERT INTO container (container_id, site_id, status, location_id) VALUES ('C-9', 'hq', 'EMPTY', '0042')")
    row = db.query("SELECT job_id, pre_job_id, typeof(pre_job_id) FROM job_dependency")[0]
    assert tuple(row) == ("hq-J0012", "0007", "text")   # 숫자처럼 보여도 앞자리 0 이 사라지지 않는다
    assert db.query("SELECT location_id FROM container")[0][0] == "0042"


def test_mission_and_container_need_site(db):
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute("INSERT INTO container (container_id, status, location_id) VALUES ('C-1', 'STORED', 'A')")
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute("INSERT INTO mission (map_id, mission_type, station_location_id, status)"
                      " VALUES ('m', 'SUPPLY', 'ST-1', 'PENDING')")


# -- 제약 조건 -----------------------------------------------------------------

def test_foreign_key_violation_rejected(db):
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute("INSERT INTO mission (site_id, map_id, mission_type, item_id, station_location_id, status)"
                      " VALUES ('hq', 'm', 'SUPPLY', 999, 'ST-1', 'PENDING')")
    assert db.query("SELECT count(*) FROM mission")[0][0] == 0


def test_roadmap_edge_cascade(db):
    _seed(db)
    with db.transaction() as c:
        c.execute("DELETE FROM roadmap_node WHERE node_id='n2'")
    assert db.query("SELECT count(*) FROM roadmap_edge")[0][0] == 0


@pytest.mark.parametrize("sql", [
    "INSERT INTO user (login_id, password_hash, name, role) VALUES ('x', 'h', 'x', 'ROOT')",
    "INSERT INTO mission (site_id, map_id, mission_type, station_location_id, status) VALUES ('hq','m','SUPPLY','S','DONE')",
    "INSERT INTO mission (site_id, map_id, mission_type, station_location_id, status, pending_reason)"
    " VALUES ('hq','m','SUPPLY','S','PENDING','BUSY')",
    # 컨테이너는 location 과 로봇 중 정확히 한 곳에 있다
    "INSERT INTO container (container_id, site_id, status) VALUES ('C', 'hq', 'STORED')",
    "INSERT INTO container (container_id, site_id, status, location_id, robot_id) VALUES ('C', 'hq', 'STORED', 'A', 'AMR-001')",
    "INSERT INTO job_dependency (job_id, pre_job_id) VALUES ('hq-J0001', 'hq-J0001')",
    "INSERT INTO strategy_config (site_id, allocator, is_active) VALUES ('hq', 'RANDOM', 1)",
    "INSERT INTO strategy_config (site_id, allocator, is_active, traffic_control) VALUES ('hq', 'COST', 1, 'FAST')",
])
def test_check_constraints(db, sql):
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute(sql)


def test_unique_login_id(db):
    _seed(db)
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute("INSERT INTO user (login_id, password_hash, name, role) VALUES ('op1', 'h', '중복', 'ADMIN')")


def test_defaults_filled(db):
    with db.transaction() as c:
        c.execute("INSERT INTO strategy_config (site_id, allocator, is_active) VALUES ('hq', 'GREEDY', 1)")
    row = db.query("SELECT traffic_control, on_predecessor_failed, w_travel, created_at FROM strategy_config")[0]
    assert (row["traffic_control"], row["on_predecessor_failed"], row["w_travel"]) == ("ZONE", "HOLD", 1.0)
    assert row["created_at"]


# -- 트랜잭션·수명 주기 --------------------------------------------------------

def test_transaction_rolls_back_on_error(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            c.execute("INSERT INTO item (item_code, name) VALUES ('A', 'a')")
            raise RuntimeError("중간 실패")
    assert db.query("SELECT count(*) FROM item")[0][0] == 0
    # 실패 뒤에도 계속 쓸 수 있다
    with db.transaction() as c:
        c.execute("INSERT INTO item (item_code, name) VALUES ('A', 'a')")
    assert db.query("SELECT count(*) FROM item")[0][0] == 1


def test_partial_failure_keeps_nothing(db):
    # 한 트랜잭션 안의 두 번째 문장이 제약에 걸리면 첫 번째도 남지 않는다
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute("INSERT INTO item (item_code, name) VALUES ('A', 'a')")
            c.execute("INSERT INTO item (item_code, name) VALUES ('A', 'dup')")
    assert db.query("SELECT count(*) FROM item")[0][0] == 0


def test_closed_db_rejects_access(tmp_path):
    db = AppDb(tmp_path)
    db.close()
    db.close()   # 두 번 닫아도 된다
    with pytest.raises(AppDbError):
        db.query("SELECT 1")
    with pytest.raises(AppDbError):
        with db.transaction():
            pass


def test_newer_schema_version_refused(tmp_path):
    conn = sqlite3.connect(tmp_path / DB_NAME)
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    conn.commit()
    conn.close()
    with pytest.raises(AppDbError):
        AppDb(tmp_path)
    conn = sqlite3.connect(tmp_path / DB_NAME)
    try:   # 건드리지 않고 거절한다
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION + 1
        assert _tables(conn) == set()
    finally:
        conn.close()


def test_concurrent_writes_from_threads(db):
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(50):
                with db.transaction() as c:
                    c.execute("INSERT INTO item (item_code, name) VALUES (?, ?)", (f"T{n}-{i}", "x"))
                db.query("SELECT count(*) FROM item")
        except BaseException as exc:  # noqa: BLE001 — 스레드 예외를 본 스레드로 넘긴다
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert db.query("SELECT count(*) FROM item")[0][0] == 400
