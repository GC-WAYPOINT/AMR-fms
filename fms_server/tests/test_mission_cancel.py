"""미션 취소 (FR-U-11, 설계서 6.2-10 · API-163): 하위 작업 연쇄 취소, 잠금 해제, 실린 컨테이너 정리 작업."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fms_server.main import app
from fms_server.missions import MissionConflict
from fms_server.task import JobError, JobStatus
from fms_server.tests.test_inventory_tracking import Events
from fms_server.tests.test_missions import Env


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    e.events = Events()
    e.planner._events = e.events
    e.cancels = []

    def cancel(job_id, *, actor=None, reason=None):   # JobCoordinator.cancel 흉내
        job = e.jobs.get(job_id)
        if job.status.terminal:
            raise JobError("이미 종료")
        dispatched = job.status in (JobStatus.ASSIGNED, JobStatus.WORKING)
        job.status = JobStatus.CANCELING if dispatched else JobStatus.CANCELED
        e.jobs.save(job)
        e.cancels.append((job_id, reason))
        if job.status == JobStatus.CANCELED:
            e.planner.on_job_finished(job)
        return job

    e.planner.cancel_job = cancel
    yield e
    e.db.close()


def mission(env, kind="SUPPLY", **kw):
    return env.planner.create("hq", kind, "ST-1", item_code="BOLT" if kind in ("SUPPLY", "EXCHANGE") else None, **kw)["mission"]


def test_cancel_pending_jobs_and_unlock(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    env.at_station("OLD", None, 0, "ST-1")
    m = mission(env, "EXCHANGE")
    retrieve, supply = (j["job_id"] for j in m["jobs"])
    result = env.planner.cancel(m["mission_id"], actor="op01")
    assert result["status"] == "CANCELED" and result["canceled_jobs"] == [supply, retrieve]   # 후속부터
    assert result["cleanup_jobs"] == [] and result["warnings"] == []
    assert env.jobs.get(retrieve).status == env.jobs.get(supply).status == JobStatus.CANCELED
    got = env.planner.get(m["mission_id"])
    assert got["status"] == "CANCELED" and got["finished_at"] is not None   # ON_HOLD 로 바뀌지 않는다
    assert env.slot_locks() == {}
    assert env.db.query("SELECT COUNT(*) FROM container WHERE reserved_mission_id IS NOT NULL")[0][0] == 0
    assert "mission.on_hold" not in env.events.kinds() and "mission.canceled" in env.events.kinds()


def test_cancel_pending_mission_without_jobs(env):
    m = mission(env)   # 재고 없음 → PENDING
    assert env.planner.cancel(m["mission_id"])["canceled_jobs"] == []
    assert env.planner.get(m["mission_id"])["status"] == "CANCELED"
    env.planner.tick(now=10**9)   # 재시도 대상이 아니다
    assert env.planner.get(m["mission_id"])["status"] == "CANCELED"


def test_loaded_container_gets_cleanup_drop(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    env.robot("AMR-001", 7, 2)   # BF-1(8,2) 이 BF-2(2,6) 보다 가깝다
    m = mission(env)
    job = env.jobs.get(m["jobs"][0]["job_id"])
    job.robot_id, job.status = "AMR-001", JobStatus.WORKING
    env.jobs.save(job)
    env.planner.on_command_done(job, 0, job.commands[0])   # PICK 완료 — 로봇 위
    result = env.planner.cancel(m["mission_id"])
    assert env.jobs.get(job.job_id).status == JobStatus.CANCELING
    [cleanup_id] = result["cleanup_jobs"]
    cleanup = env.jobs.get(cleanup_id)
    assert cleanup.robot_id == "AMR-001" and cleanup.priority == 5 and cleanup.auto_assign
    assert [(c.kind, c.target, c.params["payload_id"]) for c in cleanup.commands] == [("drop", "BF-1", "BOX-1")]
    assert env.db.query("SELECT COUNT(*) FROM mission_job WHERE job_id = ?", (cleanup_id,))[0][0] == 0
    # 정리 작업이 끝나면 재고가 버퍼로 옮겨진다
    cleanup.status = JobStatus.WORKING
    env.planner.on_command_done(cleanup, 0, cleanup.commands[0])
    assert env.container("BOX-1")["location_id"] == "BF-1"


def test_no_free_buffer_warns(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("E-1", None, 0, "S2"), ("E-2", None, 0, "S3"))
    env.robot("AMR-001", 7, 2)
    for cid, buf in (("E-1", "BF-1"), ("E-2", "BF-2")):   # 버퍼 두 곳을 채운다
        env.inventory.adjust("hq", cid, location=buf, reason="t", location_types={"BF-1": "buffer", "BF-2": "buffer"})
    m = mission(env)
    job = env.jobs.get(m["jobs"][0]["job_id"])
    job.robot_id, job.status = "AMR-001", JobStatus.WORKING
    env.planner.on_command_done(job, 0, job.commands[0])
    result = env.planner.cancel(m["mission_id"])
    assert result["cleanup_jobs"] == [] and "운영자 확인" in result["warnings"][0]
    assert env.events.kinds()[-1] == "mission.cleanup_needed"


def test_cancel_finished_mission_conflict(env):
    m = mission(env)
    env.planner.cancel(m["mission_id"])
    with pytest.raises(MissionConflict):
        env.planner.cancel(m["mission_id"])


def test_rest_cancel(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    m = mission(env)
    with TestClient(app) as client:
        saved = {k: getattr(app.state, k) for k in ("sites", "db", "jobs", "missions")}
        app.state.sites, app.state.db, app.state.jobs, app.state.missions = env.registry, env.db, env.jobs, env.planner
        try:
            url = f"/api/v1/sites/hq/missions/{m['mission_id']}/cancel"
            r = client.post(url, json={})
            assert r.status_code == 200, r.text
            assert r.json()["canceled_jobs"] == [m["jobs"][0]["job_id"]]
            assert client.post(url, json={}).status_code == 409
            assert client.post("/api/v1/sites/hq/missions/999/cancel", json={}).status_code == 404
            env.registry.create_site("b2", "2공장")
            assert client.post(f"/api/v1/sites/b2/missions/{m['mission_id']}/cancel", json={}).status_code == 404
        finally:
            for k, v in saved.items():
                setattr(app.state, k, v)
