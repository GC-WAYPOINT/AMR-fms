"""배정 근거 기록 (FR-S-25, 설계서 TB-29 assignment_log).

작업을 로봇에 배정할 때 후보 로봇마다 비용 항목(`terms`, JSON)·합계·순위와 선택 여부를 남긴다.
작업 상세(FR-U-10)의 「배정 근거」는 마지막 배정의 상위 3행이다 (`latest`).

- 비용 항목은 `assign.rank_candidates` 가 계산한 값이다 (m 환산: travel 거리, floor 승강기 벌점, battery 배터리 가산,
  wait AI 대기 가산). 비용함수 5항·전략(COST·OPT)은 FR-S-04·FR-S-23 에서 바뀌며 이 표의 terms 키도 그때 늘어난다.
- 후보는 비용 순 상위 TOP_K 와 선택된 로봇만 남긴다 (로봇이 많아도 행이 늘지 않게).
- JobCoordinator.assignment_recorders 에서 불린다 (코디네이터 락 안). AppDb 는 가장 안쪽 락이라 그대로 써도 된다.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Optional

from fms_server.appdb import AppDb

log = logging.getLogger("fms.assignment_log")

TOP_K = 5
STRATEGY = "GREEDY"   # 현재 배정 루프 (FR-S-04 전략 객체 전까지)


class AssignmentLog:
    def __init__(self, db: AppDb) -> None:
        self._db = db

    def record(self, job, robot_id: str, ranked: list[str], terms: dict, *,
               strategy: str = STRATEGY, trigger: str = "ASSIGN") -> None:
        now = time.time()   # 한 회차의 행은 같은 시각 (latest 가 회차를 이것으로 묶는다)
        keep = ranked[:TOP_K]
        if robot_id not in keep:
            keep.append(robot_id)
        rows = []
        for rid in keep:
            t = terms.get(rid) or {}
            rows.append((job.job_id, rid, strategy, trigger, json.dumps(t, ensure_ascii=False),
                         float(t.get("total", 0.0)), ranked.index(rid) + 1 if rid in ranked else len(ranked) + 1,
                         1 if rid == robot_id else 0, now))
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT INTO assignment_log (job_id, robot_id, strategy, trigger_kind, terms, total, rank_no, chosen,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)

    def latest(self, job_id: str, limit: int = 3) -> list[dict]:
        """마지막 배정 회차의 후보 (순위순, 최대 limit)."""
        last = self._db.query("SELECT MAX(created_at) FROM assignment_log WHERE job_id = ? AND chosen = 1", (job_id,))
        if not last or last[0][0] is None:
            return []
        rows = self._db.query(
            "SELECT robot_id, strategy, trigger_kind, terms, total, rank_no, chosen, created_at FROM assignment_log"
            " WHERE job_id = ? AND created_at = ? ORDER BY rank_no LIMIT ?", (job_id, last[0][0], limit))
        return [dict(r) | {"terms": json.loads(r["terms"]), "chosen": bool(r["chosen"])} for r in rows]

    def history(self, job_id: str) -> list[dict]:
        rows = self._db.query("SELECT * FROM assignment_log WHERE job_id = ? ORDER BY created_at, rank_no", (job_id,))
        return [dict(r) | {"terms": json.loads(r["terms"]), "chosen": bool(r["chosen"])} for r in rows]


def recorder(store: AssignmentLog, trigger: Optional[str] = None):
    """JobCoordinator.assignment_recorders 에 거는 함수."""
    def _record(job, robot_id, ranked, terms, strategy=STRATEGY, trigger_kind=None):
        store.record(job, robot_id, list(ranked), terms, strategy=strategy,
                     trigger=trigger_kind or trigger or "ASSIGN")
    return _record
