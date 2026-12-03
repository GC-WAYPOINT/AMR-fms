"""업무 DB — 새 데이터(사용자·미션·재고·예약·로드맵·실험·AI 기록)를 `fms.db`(sqlite3)에 둔다 (INF-01).

팀 지침 6절: MySQL 로 옮기지 않는다. 기존 JSON 파일(현장·맵·location·작업)과 `events.db`(이력)는
그대로 두고, 새 데이터만 여기에 만든다. 스키마 원본은 `fms_server/sql/Data.sql` 이다.

- 파일: `{FMS_DATA_ROOT}/fms.db`. 보존 기간으로 지우는 `events.db` 와 섞지 않는다.
- 연결: 단일 프로세스·worker 1개 전제라 연결 하나를 RLock 으로 나눠 쓴다 (`EventLog` 와 같은 방식).
  WAL 모드, `foreign_keys` 는 연결 단위 설정이라 열 때마다 켠다.
- 스키마: 열 때마다 `Data.sql` 을 실행한다 (`IF NOT EXISTS` 라 기존 데이터는 그대로).
  버전은 `PRAGMA user_version` 에 적고, 이 코드보다 새 버전 파일이면 열지 않는다.
- 쓰기는 `transaction()` 안에서 한다. 예외가 나면 전부 되돌린다.

JSON 쪽 식별자(job_id, location 이름, map_id, robot_id)는 다른 저장소라 외래키를 걸지 않는다 (논리 참조).
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Sequence

log = logging.getLogger("fms.appdb")

DB_NAME = "fms.db"
SCHEMA_PATH = Path(__file__).parent / "sql" / "Data.sql"
# Data.sql 을 바꿔 기존 파일에 변환이 필요해지면 올리고 _open 에 변환 단계를 더한다.
SCHEMA_VERSION = 1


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
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            if version != SCHEMA_VERSION:
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.commit()
        log.info("업무 DB 열림: %s (스키마 v%d)", self.path, SCHEMA_VERSION)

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
