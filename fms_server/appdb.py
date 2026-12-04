"""업무 DB — 새 데이터(사용자·미션·재고·예약·로드맵·실험·AI 기록)를 `fms.db`(sqlite3)에 둔다 (INF-01).

팀 지침 6절: MySQL 로 옮기지 않는다. 기존 JSON 파일(현장·맵·location·작업)과 `events.db`(이력)는
그대로 두고, 새 데이터만 여기에 만든다. 스키마 원본은 `fms_server/sql/Data.sql` 이다.

- 파일: `{FMS_DATA_ROOT}/fms.db`. 보존 기간으로 지우는 `events.db` 와 섞지 않는다.
- 연결: 단일 프로세스·worker 1개 전제라 연결 하나를 RLock 으로 나눠 쓴다 (`EventLog` 와 같은 방식).
  WAL 모드, `foreign_keys` 는 연결 단위 설정이라 열 때마다 켠다.
- 스키마: 열 때마다 `Data.sql` 을 실행한다 (`IF NOT EXISTS` 라 기존 데이터는 그대로).
  버전은 `PRAGMA user_version` 에 적고, 이 코드보다 새 버전 파일이면 열지 않는다.
- 시각: 모든 시각 컬럼은 UTC Unix epoch 초(REAL)다. `events.db` 의 `ts` 와 같은 단위다 (`now()`).
  `updated_at` 은 UPDATE 때 트리거가 갱신한다. REST 응답의 `*_at` 은 기존 API 처럼 ISO 8601 UTC 문자열로
  내보낸다 (`iso()`). DB 는 epoch, API 는 ISO 다.
- 쓰기는 `transaction()` 안에서 한다. 예외가 나면 전부 되돌린다.

JSON 쪽 식별자(job_id, location 이름, map_id, robot_id)는 다른 저장소라 외래키를 걸지 않는다 (논리 참조).
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional, Sequence

log = logging.getLogger("fms.appdb")

DB_NAME = "fms.db"
SCHEMA_PATH = Path(__file__).parent / "sql" / "Data.sql"
# Data.sql 을 바꿔 기존 파일에 변환이 필요해지면 올리고 _open 에 변환 단계를 더한다.
#   v1 (#119): 시각 컬럼 TEXT('YYYY-MM-DD HH:MM:SS.fff', UTC)
#   v2       : 시각 컬럼 REAL(UTC epoch 초) + updated_at 트리거 — _migrate_v1
SCHEMA_VERSION = 2

# 시각 컬럼 이름 규칙 (Data.sql 머리말). v1 → v2 변환 대상을 고를 때 쓴다.
_TIME_COLUMN = re.compile(r"(_at|locked_until)$")


def now() -> float:
    """업무 DB 에 넣을 현재 시각 (UTC epoch 초). DEFAULT 와 같은 기준이다."""
    return time.time()


def iso(epoch: Optional[float]) -> Optional[str]:
    """DB 의 epoch 초를 REST 응답용 ISO 8601 UTC 문자열로 (jobs·locations 의 `*_at` 과 같은 형식)."""
    return None if epoch is None else datetime.fromtimestamp(epoch, timezone.utc).isoformat()


class AppDbError(RuntimeError):
    pass


class AppDb:
    def __init__(self, data_root) -> None:
        self.path = Path(data_root) / DB_NAME
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        try:
            self._open()
        except Exception:
            self._db.close()
            raise

    def _open(self) -> None:
        db = self._db
        db.row_factory = sqlite3.Row
        with self._lock:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise AppDbError(f"{self.path} 의 스키마 버전 {version} 이 이 서버({SCHEMA_VERSION})보다 새롭다")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            schema = SCHEMA_PATH.read_text(encoding="utf-8")
            if version == 1:
                self._migrate_v1(schema)
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(schema)
            if version != SCHEMA_VERSION:
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.commit()
        log.info("업무 DB 열림: %s (스키마 v%d)", self.path, SCHEMA_VERSION)

    def _migrate_v1(self, schema: str) -> None:
        """v1 의 TEXT 시각 컬럼을 REAL epoch 초로 바꾼다. 데이터는 보존한다.

        sqlite 는 컬럼 타입을 바꾸지 못하므로 시각 컬럼이 있는 테이블만 이름을 바꿔 두고
        Data.sql 로 새로 만든 뒤 옮겨 담는다. legacy_alter_table 을 켜서 자식 테이블의
        외래키가 옛 이름을 따라가지 않게 한다. 실패하면 전부 되돌리고 서버를 띄우지 않는다.
        인덱스·트리거는 옛 테이블과 함께 지워지고 _open 이 Data.sql 을 다시 실행할 때 생긴다.
        """
        db = self._db
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        targets = {}
        for table in tables:
            cols = [r[1] for r in db.execute(f'PRAGMA table_info("{table}")')]
            if any(_TIME_COLUMN.search(c) for c in cols):
                targets[table] = cols
        if not targets:
            return
        db.commit()
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("PRAGMA legacy_alter_table=ON")
        try:
            script = ["BEGIN;"]
            script += [f'ALTER TABLE "{t}" RENAME TO "{t}__v1";' for t in targets]
            script.append(schema)
            for table, cols in targets.items():
                names = ", ".join(f'"{c}"' for c in cols)
                values = ", ".join(
                    f'CASE WHEN "{c}" IS NULL THEN NULL ELSE (julianday("{c}") - 2440587.5) * 86400.0 END'
                    if _TIME_COLUMN.search(c) else f'"{c}"' for c in cols)
                script.append(f'INSERT INTO "{table}" ({names}) SELECT {values} FROM "{table}__v1";')
            script += [f'DROP TABLE "{t}__v1";' for t in targets]
            # 버전도 같은 트랜잭션에 적는다. 변환이 두 번 돌면 REAL 값을 날짜로 다시 읽어 망가진다.
            script.append("PRAGMA user_version=2;")
            script.append("COMMIT;")
            db.executescript("\n".join(script))
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.execute("PRAGMA legacy_alter_table=OFF")
        log.info("업무 DB v1 → v2 변환: 시각 컬럼 REAL (%s)", ", ".join(targets))

    # -- 접근 -------------------------------------------------------------

    @property
    def lock(self):
        return self._lock

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """락을 잡고 연결을 넘긴다. 정상 종료면 commit, 예외면 rollback 하고 예외를 다시 던진다."""
        with self._lock:
            self._check_open()
            try:
                yield self._db
            except BaseException:
                self._db.rollback()
                raise
            else:
                self._db.commit()

    def query(self, sql: str, params: Sequence = ()) -> list[sqlite3.Row]:
        """읽기 전용 조회. 쓰기는 transaction() 으로 한다."""
        with self._lock:
            self._check_open()
            return self._db.execute(sql, params).fetchall()

    def _check_open(self) -> None:
        if self._closed:
            raise AppDbError("업무 DB 가 닫혔다")

    # -- 수명 주기 --------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._db.close()
                self._closed = True
