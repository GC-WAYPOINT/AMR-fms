"""FR-S-13 기존 TB-20/21 연결·격리 범위·원자적 재집계·API 권한."""
from datetime import datetime, timezone

import pytest

from fms_server.appdb import AppDb
from fms_server.events import EventLog
from fms_server.experiments import ScenarioStore, validate_yaml
from fms_server.run_metrics import RunMetricStore, RunMetricConflict, RunMetricError, RunMetricNotFound
from fms_server.task import JobStatus, JobStore
from fms_server.tests.test_presets_allocator import env  # noqa: F401

T = 1_700_000_000.0


def iso(ts):
    return datetime.fromtimestamp(T+ts, timezone.utc).isoformat()


def register(db, scenario, run_id="run-a", start=T, end=T+100, status="DONE"):
    # FR-A-19의 실행 등록을 대신하는 시험 fixture. 운영 코드에 실행 생성/상태 변경은 추가하지 않는다.
    with db.transaction() as conn:
        conn.execute("INSERT INTO experiment_run(run_id,scenario_id,seed,status,host,commits,started_at,finished_at) "
                     "VALUES (?,?,1,?,'pytest','{}',?,?)", (run_id, scenario, status, start, end))


@pytest.fixture
def setup(env, tmp_path):
    client, registry, _, _, _, _ = env
    db = AppDb(tmp_path / "metrics-db")
    events = EventLog(tmp_path / "metrics-events", retention_days=0)
    jobs = JobStore(tmp_path / "metrics-jobs")
    text = "name: cond4-metrics\nsite_id: hq\nmap_id: f1\nrobots: 2\nduration_sec: 100\nseeds: [1]\n"
    scenario = ScenarioStore(db).create(validate_yaml(text, registry), text)["scenario_id"]
    register(db, scenario)
    store = RunMetricStore(db, events, jobs, registry, clock=lambda: T+100)
    yield store, db, events, jobs, scenario, client
    events.stop()
    db.close()


def job(jobs, external_id="run-a-M1", robot="R1", map_id="f1", system=None):
    j = jobs.create("hq", [{"type": "move", "target": "a1"}], robot, external_id=external_id,
                    resolved_steps=[{"map_id": map_id, "pose": {"x": 1, "y": 1, "theta": 0}}], system=system)
    j.status, j.created_at, j.dispatched_at, j.updated_at = JobStatus.SUCCESS, iso(-10), iso(0), iso(80)
    jobs.save(j)
    return j


def fill(events, jobs):
    j = job(jobs)
    events.record("job.success", ts=T+80, site_id="hq", robot_id="R1", job_id=j.job_id, duration=80)
    events.record("robot.usage", ts=T+110, site_id="hq", robot_id="R1", status="working", seconds=110)
    events.record("robot.usage", ts=T+100, site_id="hq", robot_id="R2", status="working", seconds=100)
    events.record("traffic.wait", ts=T+20, site_id="hq", robot_id="R1", job_id=j.job_id, phase="at_wait")
    events.record("traffic.wait_end", ts=T+60, site_id="hq", robot_id="R1", job_id=j.job_id,
                  phase="at_wait", seconds=40)
    events.record("OVERLAP", ts=T+70, site_id="hq", robots=["R1", "R2"], map_id="f1")
    events.record("OVERLAP", ts=T+71, site_id="hq", robots=["R1", "outsider"], map_id="f1")
    events.record("traffic.deadlock", ts=T+72, site_id="hq", robots=["R1", "R2"])
    events.record("DEADLOCK_DETECTED", ts=T+72, site_id="hq", robots=["R1", "R2"])
    events.record("job.success", ts=T+80, site_id="other", job_id="outsider", robot_id="R1", duration=1)
    return j


def test_run_metrics_scope_formula_idempotent_and_reopen(setup):
    store, db, events, jobs, scenario, _ = setup
    j = fill(events, jobs)
    result = store.save("run-a", "hq", ["R1", "R2"])
    m = result["metrics"]
    assert result["job_ids"] == [j.job_id]
    assert m["throughput_per_h"] == 36 and m["avg_completion_s"] == 90
    assert m["busy_seconds"] == 200 and m["waiting_seconds"] == 40 and m["wait_ratio"] == .2
    assert m["overlaps"] == 1 and m["deadlocks"] == 1
    with db.transaction() as conn:
        conn.execute("INSERT INTO experiment_metric VALUES ('run-a','mission_p95_s',123)")
    assert store.save("run-a", "hq", ["R2", "R1"])["metrics"] == m
    assert store.stored("run-a")["metrics"]["mission_p95_s"] == 123  # 다른 담당자의 키는 보존
    with AppDbReopen(db.path.parent) as reopened:
        assert RunMetricStore(reopened, events, jobs, store.registry).stored("run-a")["metrics"]["wait_ratio"] == .2
    assert db.query("SELECT COUNT(*) FROM experiment_metric WHERE run_id='run-a' AND metric_key='overlaps'")[0][0] == 1


class AppDbReopen:
    def __init__(self, path): self.path = path
    def __enter__(self): self.db = AppDb(self.path); return self.db
    def __exit__(self, *args): self.db.close()


def test_running_preview_but_no_write_and_empty_data(setup):
    store, db, events, jobs, scenario, _ = setup
    with db.transaction() as conn:
        conn.execute("UPDATE experiment_run SET status='RUNNING', finished_at=NULL")
    out = store.compute("run-a", "hq", ["R1", "R2"])
    assert out["metrics"]["completed"] == 0 and out["metrics"]["wait_ratio"] is None
    with pytest.raises(RunMetricConflict):
        store.save("run-a", "hq", ["R1", "R2"])
    assert store.stored("run-a")["metrics"] == {}


def test_overlapping_run_is_rejected_before_persistence(setup):
    store, db, events, jobs, scenario, _ = setup
    register(db, scenario, "run-b", start=T+50, end=T+150)
    with pytest.raises(RunMetricConflict, match="구간이 겹쳐"):
        store.save("run-a", "hq", ["R1", "R2"])
    assert store.stored("run-a")["metrics"] == {}


def test_adjacent_runs_are_separate_and_unrelated_robot_events_ignored(setup):
    store, db, events, jobs, scenario, _ = setup
    fill(events, jobs)
    register(db, scenario, "run-b", start=T+100, end=T+200)
    other = job(jobs, "run-b-M1", robot="R3")
    other.created_at, other.dispatched_at, other.updated_at = iso(100), iso(100), iso(190)
    jobs.save(other)
    events.record("job.success", ts=T+150, site_id="hq", robot_id="R3", job_id=other.job_id, duration=50)
    events.record("robot.usage", ts=T+100, site_id="hq", robot_id="R3", status="working", seconds=100)
    a = store.save("run-a", "hq", ["R1", "R2"])
    b = store.save("run-b", "hq", ["R3", "R4"])
    assert a["metrics"]["completed"] == 1 and a["metrics"]["busy_seconds"] == 200
    assert b["metrics"]["completed"] == 1 and b["metrics"]["busy_seconds"] == 0
    assert b["metrics"]["overlaps"] == 0


@pytest.mark.parametrize("robot,map_id", [("outside", "f1"), ("R1", "other-map")])
def test_job_scope_mismatch_is_rejected(setup, robot, map_id):
    store, db, events, jobs, scenario, _ = setup
    job(jobs, robot=robot, map_id=map_id)
    with pytest.raises(RunMetricConflict, match="맵·로봇"):
        store.compute("run-a", "hq", ["R1", "R2"])


def test_unmarked_normal_job_is_rejected_not_silently_counted(setup):
    store, db, events, jobs, scenario, _ = setup
    job(jobs, external_id=None)
    with pytest.raises(RunMetricConflict, match="실행 밖"):
        store.save("run-a", "hq", ["R1", "R2"])


def test_errors_and_zero_denominator_are_not_stored_as_zero(setup):
    store, db, events, jobs, scenario, _ = setup
    with pytest.raises(RunMetricNotFound): store.compute("nope", "hq", ["R1", "R2"])
    with pytest.raises(RunMetricError): store.compute("run-a", "hq", ["R1", "R1"])
    with pytest.raises(RunMetricError): store.compute("run-a", "nope", ["R1", "R2"])
    store.save("run-a", "hq", ["R1", "R2"])
    out = store.stored("run-a")["metrics"]
    assert out["completed"] == 0 and out["throughput_per_h"] == 0
    assert "wait_ratio" not in out and "avg_completion_s" not in out


def test_scope_link_via_mission_table(setup):
    store, db, events, jobs, scenario, _ = setup
    j = job(jobs, external_id=None)
    with db.transaction() as conn:
        cur = conn.execute("INSERT INTO mission(map_id,site_id,mission_type,station_location_id,run_id,status) "
                           "VALUES ('f1','hq','SUPPLY','a1','run-a','COMPLETED')")
        conn.execute("INSERT INTO mission_job(mission_id,job_id,seq) VALUES (?,?,0)", (cur.lastrowid, j.job_id))
    assert store.compute("run-a", "hq", ["R1", "R2"])["job_ids"] == [j.job_id]


def test_run_metrics_api_preview_save_and_role(setup):
    from fms_server.main import app
    from fms_server.auth import required_role
    store, db, events, jobs, scenario, client = setup
    old = app.state.db, app.state.events, app.state.jobs
    app.state.db, app.state.events, app.state.jobs = db, events, jobs
    try:
        fill(events, jobs)
        url = "/api/v1/experiments/runs/run-a/metrics"
        scope = {"site_id": "hq", "robot_ids": ["R1", "R2"]}
        assert client.get(url).json()["metrics"] == {}
        assert client.post(url+"/preview", json=scope).json()["metrics"]["overlaps"] == 1
        assert client.get(url).json()["metrics"] == {}
        assert client.post(url, json=scope).status_code == 200
        assert client.get(url).json()["metrics"]["overlaps"] == 1
        assert client.post(url, json={**scope, "robot_ids": []}).status_code == 422
        assert client.post(url.replace("run-a", "nope"), json=scope).status_code == 404
        assert required_role("POST", url) == "admin" and required_role("GET", url) == "admin"
        canonical = client.get("/api/v1/metrics/kpi", params={"site_id": "hq", "from": T, "to": T+100})
        assert canonical.status_code == 200
        assert canonical.json()["overlaps"] == 2 and canonical.json()["wait_ratio"] == .2
        assert canonical.json()["avg_completion_s"] == 90
        assert required_role("GET", "/api/v1/metrics/kpi") == "operator"
        assert client.get("/api/v1/metrics/kpi", params={"site_id": "hq", "from": T, "to": T}).status_code == 422
    finally:
        app.state.db, app.state.events, app.state.jobs = old


def test_expired_events_cannot_replace_archived_metrics(setup):
    store, db, events, jobs, scenario, _ = setup
    store.save("run-a", "hq", ["R1", "R2"])
    events.retention_days = 30
    store.clock = lambda: T + 31*86400
    with pytest.raises(RunMetricConflict, match="보존 기간"):
        store.save("run-a", "hq", ["R1", "R2"])
    assert store.stored("run-a")["metrics"]["completed"] == 0


def test_changed_run_during_computation_cannot_store_stale_values(setup, monkeypatch):
    store, db, events, jobs, scenario, _ = setup
    original = store.compute
    def changed(*args):
        result = original(*args)
        with db.transaction() as conn:
            conn.execute("UPDATE experiment_run SET finished_at=finished_at+1 WHERE run_id='run-a'")
        return result
    monkeypatch.setattr(store, "compute", changed)
    with pytest.raises(RunMetricConflict, match="집계 중"):
        store.save("run-a", "hq", ["R1", "R2"])
    assert store.stored("run-a")["metrics"] == {}


def test_wrong_map_overlap_is_excluded(setup):
    store, db, events, jobs, scenario, _ = setup
    events.record("OVERLAP", site_id="hq", ts=T+10, robots=["R1", "R2"], map_id="other")
    assert store.compute("run-a", "hq", ["R1", "R2"])["metrics"]["overlaps"] == 0


def test_external_run_prefix_uses_longest_registered_id(setup):
    store, db, events, jobs, scenario, _ = setup
    register(db, scenario, "run-a-extra", start=T+100, end=T+200)
    j = job(jobs, "run-a-extra-M1")
    j.dispatched_at, j.updated_at = iso(100), iso(190)
    jobs.save(j)
    assert store.compute("run-a", "hq", ["R1", "R2"])["job_ids"] == []


def test_retried_job_inherits_run_without_changing_mission_or_job_schema(setup):
    store, db, events, jobs, scenario, _ = setup
    original = job(jobs)
    retried = job(jobs, external_id=None)
    retried.retry_of = original.job_id
    jobs.save(retried)
    assert set(store.compute("run-a", "hq", ["R1", "R2"])["job_ids"]) == {original.job_id, retried.job_id}


def test_single_map_traffic_snapshot_without_resolved_steps(setup):
    store, db, events, jobs, scenario, _ = setup
    j = job(jobs)
    j.resolved_steps = []
    j.traffic = {"map_id": "f1"}
    jobs.save(j)
    assert store.compute("run-a", "hq", ["R1", "R2"])["job_ids"] == [j.job_id]


def test_system_wait_and_busy_are_in_same_scope_but_not_job_throughput(setup):
    store, db, events, jobs, scenario, _ = setup
    j = job(jobs, external_id=None, system="charge")
    events.record("job.success", site_id="hq", robot_id="R1", job_id=j.job_id, ts=T+80, system="charge")
    events.record("robot.usage", site_id="hq", robot_id="R1", ts=T+100, status="working", seconds=100)
    events.record("traffic.wait_end", site_id="hq", robot_id="R1", job_id=j.job_id,
                  ts=T+70, seconds=20, phase="at_wait")
    result = store.compute("run-a", "hq", ["R1", "R2"])
    assert result["metrics"]["completed"] == 0 and result["metrics"]["wait_ratio"] == .2
    assert result["kpi"]["totals"]["system_jobs"] == 1


def test_actual_dispatch_without_zones_records_map_evidence(setup, env):
    import time
    store, db, events, jobs, scenario, client = setup
    _, registry, actual_jobs, coord, _, online = env
    online('AMR-001'); online('AMR-002')
    store.jobs = actual_jobs
    store.clock = time.time
    with db.transaction() as conn:
        conn.execute("UPDATE experiment_run SET status='RUNNING', started_at=?, finished_at=NULL", (time.time()-1,))
    previous = coord._events, coord.traffic.events
    coord._events = coord.traffic.events = events
    try:
        j = actual_jobs.create('hq', [{'type':'move','target':'a1'}], 'AMR-001', external_id='run-a-M1')
        coord.dispatch(j.job_id)
        assert j.resolved_steps == [] and not j.traffic
        assert events.query(job=j.job_id, kind='job.assigned')[0]['data']['map_id'] == 'f1'
        assert store.compute('run-a','hq',['AMR-001','AMR-002'])['job_ids'] == [j.job_id]
    finally:
        coord._events, coord.traffic.events = previous
