"""실험 실행 기록·모니터 (FR-A-19, 설계서 API-134~137 · 그림 6.51 · TB-20 experiment_run · TB-21 experiment_metric).

실험은 팀원 PC 에서 러너(AMR-simulator `experiments/runner.py --monitor URL`)로 돌린다. 러너가 실행을 등록하고
(API-134) 진행률·CPU·실시간 지표를 주기적으로 보고(API-136)하면, 관리자는 SC-A13 에서 보고 중지를 요청(API-137)한다.
중지 요청은 상태만 STOP_REQUESTED 로 바꾸고, 러너가 다음 보고 때 응답의 status 를 보고 정리한 뒤 끝낸다.

- 끝 상태: DONE · FAILED · INVALID. DONE 보고인데 cpu_max 가 CPU_INVALID_PCT(90%)를 넘었으면 INVALID 로 기록한다
  (설계서: 측정 PC 가 포화된 실행은 비교에서 뺀다).
- 최종 지표(metrics)는 experiment_metric 에 run_id·metric_key·value 로 저장한다 (FR-S-13 실행 단위 집계).
- 실시간 값(현재 CPU, 진행 중 지표)은 메모리에만 둔다. 서버를 재시작하면 다음 보고 때 다시 채워진다.
"""
from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timezone
from threading import Lock
from typing import Optional

RUN_STATUSES = ("RUNNING", "STOP_REQUESTED", "DONE", "FAILED", "INVALID")
FINAL = ("DONE", "FAILED", "INVALID")
CPU_INVALID_PCT = 90.0
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class RunError(ValueError):
    """잘못된 요청 (422)."""


class RunNotFound(LookupError):
    """없는 실행·시나리오 (404)."""


class RunConflict(RuntimeError):
    """상태 충돌 (409)."""


def _iso(ts: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def _number(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise RunError(f"{name} 는 유한한 숫자여야 한다")
    return float(value)


class RunStore:
    def __init__(self, db) -> None:
        self.db = db
        self._live: dict[str, dict] = {}   # run_id -> {cpu, live{}, reported_at}
        self._lock = Lock()

    # -- 조회 ------------------------------------------------------------------

    def _out(self, row, metrics: dict) -> dict:
        r = dict(row)
        live = self._live.get(r["run_id"], {})
        return {
            "run_id": r["run_id"], "scenario_id": r["scenario_id"], "scenario": r.get("scenario"),
            "seed": r["seed"], "status": r["status"], "host": r["host"], "progress": r["progress"],
            "cpu_max": r["cpu_max"], "cpu": live.get("cpu"), "live": live.get("live") or {},
            "reported_at": _iso(live.get("reported_at")),
            "commits": json.loads(r["commits"]) if r["commits"] else {}, "log_prefix": r["log_prefix"],
            "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
            "elapsed_s": round(((r["finished_at"] or time.time()) - r["started_at"]), 1) if r["started_at"] else None,
            "metrics": metrics,
        }

    def _metrics(self, run_ids: list[str]) -> dict[str, dict]:
        if not run_ids:
            return {}
        marks = ",".join("?" * len(run_ids))
        out: dict[str, dict] = {}
        for row in self.db.query(f"SELECT run_id, metric_key, value FROM experiment_metric WHERE run_id IN ({marks})",
                                 tuple(run_ids)):
            out.setdefault(row["run_id"], {})[row["metric_key"]] = row["value"]
        return out

    _SELECT = ("SELECT r.*, s.name AS scenario FROM experiment_run r "
               "LEFT JOIN experiment_scenario s ON s.scenario_id = r.scenario_id")

    def list(self, status: Optional[str] = None, limit: int = 100) -> list[dict]:
        if status:
            wanted = [s.strip().upper() for s in status.split(",") if s.strip()]
            bad = [s for s in wanted if s not in RUN_STATUSES]
            if bad:
                raise RunError(f"알 수 없는 상태: {', '.join(bad)}")
            marks = ",".join("?" * len(wanted))
            rows = self.db.query(f"{self._SELECT} WHERE r.status IN ({marks}) ORDER BY r.started_at DESC LIMIT ?",
                                 (*wanted, limit))
        else:
            rows = self.db.query(f"{self._SELECT} ORDER BY r.started_at DESC LIMIT ?", (limit,))
        metrics = self._metrics([r["run_id"] for r in rows])
        return [self._out(r, metrics.get(r["run_id"], {})) for r in rows]

    def get(self, run_id: str) -> dict:
        rows = self.db.query(f"{self._SELECT} WHERE r.run_id = ?", (run_id,))
        if not rows:
            raise RunNotFound(f"실행 {run_id} 이(가) 없다")
        return self._out(rows[0], self._metrics([run_id]).get(run_id, {}))

    # -- 러너 (API-134 · 136) ----------------------------------------------------

    def create(self, *, scenario_id: Optional[int], scenario: Optional[str], seed: int, host: str,
               commits: Optional[dict] = None, run_id: Optional[str] = None, log_prefix: Optional[str] = None) -> dict:
        if scenario_id is None:
            if not scenario:
                raise RunError("scenario_id 또는 scenario(이름)가 필요하다")
            rows = self.db.query("SELECT scenario_id FROM experiment_scenario WHERE name = ?", (scenario,))
            if not rows:
                raise RunNotFound(f"시나리오 '{scenario}' 이(가) 이 FMS 에 없다 — 먼저 저장하라 (SC-A12)")
            scenario_id = rows[0]["scenario_id"]
        elif not self.db.query("SELECT 1 FROM experiment_scenario WHERE scenario_id = ?", (scenario_id,)):
            raise RunNotFound(f"시나리오 {scenario_id} 이(가) 없다")
        now = time.time()
        run_id = run_id or f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}-s{seed}"
        if not RUN_ID_RE.match(run_id):
            raise RunError("run_id 는 영문·숫자·._:- 128자 이하")
        with self.db.transaction() as db:
            if db.execute("SELECT 1 FROM experiment_run WHERE run_id = ?", (run_id,)).fetchone():
                raise RunConflict(f"실행 {run_id} 이(가) 이미 있다")
            db.execute("INSERT INTO experiment_run(run_id, scenario_id, seed, status, host, progress, commits, log_prefix,"
                       " started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                       (run_id, scenario_id, int(seed), "RUNNING", host, 0.0, json.dumps(commits or {}, ensure_ascii=False),
                        log_prefix, now))
        return self.get(run_id)

    def report(self, run_id: str, *, progress=None, cpu=None, status: Optional[str] = None,
               metrics: Optional[dict] = None, live: Optional[dict] = None) -> dict:
        """진행 보고. 응답 status 가 STOP_REQUESTED 면 러너는 정리하고 끝낸다."""
        if progress is not None:
            progress = _number(progress, "progress")
            if not 0.0 <= progress <= 1.0:
                raise RunError("progress 는 0~1")
        if cpu is not None:
            cpu = _number(cpu, "cpu")
            if not 0.0 <= cpu <= 100.0 * 64:
                raise RunError("cpu 는 0 이상 (%)")
        if status is not None and status not in ("DONE", "FAILED"):
            raise RunError("러너가 보고하는 끝 상태는 DONE 또는 FAILED")
        clean_metrics = {str(k): _number(v, f"metrics.{k}") for k, v in (metrics or {}).items() if v is not None}
        clean_live = {str(k): _number(v, f"live.{k}") for k, v in (live or {}).items() if v is not None}
        with self.db.transaction() as db:
            row = db.execute("SELECT status, cpu_max FROM experiment_run WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFound(f"실행 {run_id} 이(가) 없다")
            if row["status"] in FINAL:
                raise RunConflict(f"실행 {run_id} 은(는) 이미 {row['status']} 이다")
            cpu_max = row["cpu_max"]
            if cpu is not None:
                cpu_max = cpu if cpu_max is None else max(cpu_max, cpu)
            new_status = row["status"]
            finished = None
            if status is not None:
                new_status = "INVALID" if status == "DONE" and (cpu_max or 0) > CPU_INVALID_PCT else status
                finished = time.time()
            db.execute("UPDATE experiment_run SET progress = COALESCE(?, progress), cpu_max = ?, status = ?,"
                       " finished_at = COALESCE(?, finished_at) WHERE run_id = ?",
                       (1.0 if status == "DONE" else progress, cpu_max, new_status, finished, run_id))
            for key, value in clean_metrics.items():
                db.execute("INSERT INTO experiment_metric(run_id, metric_key, value) VALUES (?,?,?)"
                           " ON CONFLICT(run_id, metric_key) DO UPDATE SET value = excluded.value", (run_id, key, value))
        with self._lock:
            entry = self._live.setdefault(run_id, {})
            entry["reported_at"] = time.time()
            if cpu is not None:
                entry["cpu"] = cpu
            if clean_live:
                entry["live"] = clean_live
            if status is not None:
                entry.pop("cpu", None)
        return self.get(run_id)

    # -- 관리자 (API-137) --------------------------------------------------------

    def request_stop(self, run_id: str) -> dict:
        with self.db.transaction() as db:
            row = db.execute("SELECT status FROM experiment_run WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFound(f"실행 {run_id} 이(가) 없다")
            if row["status"] != "RUNNING":
                raise RunConflict(f"실행 중(RUNNING)이 아니다: {row['status']}")
            db.execute("UPDATE experiment_run SET status = 'STOP_REQUESTED' WHERE run_id = ?", (run_id,))
        return self.get(run_id)
