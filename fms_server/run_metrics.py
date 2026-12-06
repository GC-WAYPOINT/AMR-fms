"""FR-S-13: 등록된 실험 실행의 지표 조회·저장. 실행 수명 주기(API-134~137)는 FR-A-19 범위다.

실행의 시각은 experiment_run, 맵은 experiment_scenario가 원본이다. 호출자는 격리 실행의 현장과
로봇 목록을 명시한다. 작업은 mission.run_id 또는 공식 러너의 external_id 접두어로 식별한다.
같은 맵의 중첩 실행이나 선택한 로봇의 일반 작업이 섞였으면 추정해서 저장하지 않고 거부한다.
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime

from fms_server import kpi
from fms_server.mapkit.store import MapStoreError
from fms_server.sites import SiteError


class RunMetricNotFound(LookupError):
    pass


class RunMetricConflict(RuntimeError):
    pass


class RunMetricError(ValueError):
    pass


def _epoch(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None


class RunMetricStore:
    def __init__(self, db, events, jobs, registry, recorder=None, *, clock=time.time):
        self.db, self.events, self.jobs, self.registry = db, events, jobs, registry
        self.recorder, self.clock = recorder, clock

    def compute(self, run_id, site_id, robot_ids):
        rows = self.db.query(
            "SELECT r.*, s.map_id, s.robot_count FROM experiment_run r JOIN experiment_scenario s USING(scenario_id) "
            "WHERE r.run_id = ?", (run_id,))
        if not rows:
            raise RunMetricNotFound(f"실행 {run_id} 없음 — 실행 등록은 FR-A-19 API를 사용한다")
        run = dict(rows[0])
        start, end = run["started_at"], run["finished_at"]
        end = self.clock() if end is None else end
        if start is None or not math.isfinite(start) or not math.isfinite(end) or end <= start:
            raise RunMetricConflict("실행의 유효한 started_at·finished_at이 필요하다")
        if self.events.retention_days > 0 and start < self.clock() - self.events.retention_days * 86400:
            raise RunMetricConflict("이벤트 보존 기간 밖 실행은 재집계할 수 없다. 저장된 지표를 조회해야 한다")
        robots = set(robot_ids)
        if not robots or any(not isinstance(r, str) or not r.strip() for r in robots):
            raise RunMetricError("격리 실행의 robot_ids를 명시해야 한다")
        if len(robots) != len(robot_ids) or len(robots) != run["robot_count"]:
            raise RunMetricError("robot_ids는 중복 없이 시나리오의 전체 로봇 수와 같아야 한다")
        try:
            self.registry.map_store(site_id).get_map(run["map_id"])
        except (SiteError, MapStoreError) as exc:
            raise RunMetricError("실행 시나리오의 맵이 지정한 현장에 없다") from exc
        others = self.db.query(
            "SELECT r.run_id FROM experiment_run r JOIN experiment_scenario s USING(scenario_id) "
            "WHERE r.run_id != ? AND s.map_id = ? AND r.started_at < ? "
            "AND (r.finished_at IS NULL OR r.finished_at > ?)", (run_id, run["map_id"], end, start))
        if others:
            raise RunMetricConflict("같은 맵의 실행 구간이 겹쳐 사용량·겹침을 분리할 수 없다")
        linked = {r[0] for r in self.db.query(
            "SELECT j.job_id FROM mission_job j JOIN mission m USING(mission_id) WHERE m.run_id = ?",
            (run_id,))}
        if any((r[0], r[1]) != (site_id, run["map_id"]) for r in self.db.query(
                "SELECT site_id,map_id FROM mission WHERE run_id=?", (run_id,))):
            raise RunMetricConflict("실행에 연결된 미션의 현장·맵이 다르다")
        run_ids = [r[0] for r in self.db.query("SELECT run_id FROM experiment_run")]
        self.events.flush()
        with self.events.db_lock:
            assignments = self.events.db.execute(
                "SELECT job_id,data FROM events WHERE site_id=? AND kind='job.assigned' AND ts<?",
                (site_id, end)).fetchall()
        recorded_maps = {}
        for job_id, raw in assignments:
            data = json.loads(raw)
            recorded_maps.setdefault(job_id, set()).update(
                data.get("map_ids") or ([data["map_id"]] if data.get("map_id") else []))
        candidates = self.jobs.list(site_id)
        owned, children = set(linked), {}
        for job in candidates:
            matching = [key for key in run_ids if job.external_id and job.external_id.startswith(key + "-")]
            if matching and max(matching, key=len) == run_id:
                owned.add(job.job_id)
            if job.retry_of:
                children.setdefault(job.retry_of, []).append(job.job_id)
        pending = list(owned)
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in owned:
                    owned.add(child)
                    pending.append(child)
        job_ids, run_jobs = set(), []
        for job in candidates:
            assigned = _epoch(job.dispatched_at)
            finished = _epoch(job.updated_at) if job.status.value in ("success", "failed", "canceled") else end
            active = job.robot_id in robots and assigned is not None and assigned < end and finished > start
            mine = job.job_id in owned or (job.system and active)
            if mine:
                maps = {step["map_id"] for step in job.resolved_steps}
                # 단일 맵 작업은 resolved_steps 없이 교통 스냅샷에 맵을 저장한다.
                if not maps and (job.traffic or {}).get("map_id") and not job.plan:
                    maps = {job.traffic["map_id"]}
                if not maps:
                    maps = recorded_maps.get(job.job_id, set())
                # 아직 배정되지 않은 작업은 주행 지표를 만들지 않는다. 배정된 기록은 맵 증거를 요구한다.
                if not maps and assigned is None:
                    maps = {run["map_id"]}
                if (maps != {run["map_id"]}
                        or (job.robot_id and job.robot_id not in robots)):
                    raise RunMetricConflict("실행 작업의 맵·로봇이 지정한 범위와 다르다")
                job_ids.add(job.job_id)
                run_jobs.append(job)
                continue
            if not job.system and active:
                raise RunMetricConflict("선택한 로봇에 실행 밖 일반 작업이 섞여 있다")
        snapshot = self.recorder.usage_snapshot() if self.recorder else ()
        result = kpi.compute(self.events, site_id, start, end, robot_ids=robots,
                             job_ids=job_ids, map_id=run["map_id"], usage_snapshot=snapshot)
        metrics = kpi.metric_values(result, self.events, run_jobs)
        return {"run_id": run_id, "status": run["status"], "site_id": site_id, "map_id": run["map_id"],
                "robot_ids": sorted(robots), "job_ids": sorted(job_ids), "from": start, "to": end,
                "metrics": metrics, "kpi": result}

    def save(self, run_id, site_id, robot_ids):
        result = self.compute(run_id, site_id, robot_ids)
        if result["status"] not in ("DONE", "FAILED", "INVALID"):
            raise RunMetricConflict("종료된 실행만 지표를 저장할 수 있다")
        # 계산 중 실행 관리 API가 구간을 바꾸면 낡은 값을 저장하지 않는다. AppDb 락 안에서 다른 락은 잡지 않는다.
        with self.db.transaction() as db:
            row = db.execute("SELECT status, started_at, finished_at FROM experiment_run WHERE run_id=?",
                             (run_id,)).fetchone()
            if not row or (row["status"], row["started_at"], row["finished_at"]) != (
                    result["status"], result["from"], result["to"]):
                raise RunMetricConflict("집계 중 실행 구간·상태가 바뀌었다. 다시 조회해야 한다")
            for key, value in result["metrics"].items():
                if value is None:
                    db.execute("DELETE FROM experiment_metric WHERE run_id=? AND metric_key=?", (run_id, key))
                else:
                    db.execute("INSERT INTO experiment_metric(run_id,metric_key,value) VALUES (?,?,?) "
                               "ON CONFLICT(run_id,metric_key) DO UPDATE SET value=excluded.value",
                               (run_id, key, value))
        self.events.record("kpi.run_saved", site_id=site_id, run_id=run_id, map_id=result["map_id"],
                           robot_ids=result["robot_ids"], job_ids=result["job_ids"],
                           start=result["from"], end=result["to"], metrics=result["metrics"])
        return result

    def stored(self, run_id):
        if not self.db.query("SELECT 1 FROM experiment_run WHERE run_id=?", (run_id,)):
            raise RunMetricNotFound(f"실행 {run_id} 없음")
        rows = self.db.query("SELECT metric_key,value FROM experiment_metric WHERE run_id=? ORDER BY metric_key",
                             (run_id,))
        return {"run_id": run_id, "metrics": {r["metric_key"]: r["value"] for r in rows}}
