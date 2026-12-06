"""FR-S-13 산식·구간 경계·열린 대기·겹침 사건의 회귀 시험."""
import math

import pytest

from fms_server import kpi
from fms_server.events import EventLog

T = 1_700_000_000.0 - 1_700_000_000.0 % 3600


@pytest.fixture
def events(tmp_path):
    log = EventLog(tmp_path)
    yield log
    log.stop()


def record(log, kind, ts, robot="R1", **data):
    log.record(kind, site_id="hq", robot_id=robot, ts=T+ts, **data)


def test_ratio_clips_wait_to_busy_and_query_buckets(events):
    record(events, "robot.usage", 3620, status="working", seconds=40)
    record(events, "traffic.wait", 3570, job_id="a", phase="at_wait")
    record(events, "traffic.wait_end", 3610, job_id="a", seconds=40, phase="at_wait")
    result = kpi.compute(events, "hq", T+3590, T+3620)
    assert result["totals"]["busy_seconds"] == 30
    assert result["totals"]["waiting_seconds"] == 20
    assert result["totals"]["wait_ratio"] == pytest.approx(2/3, abs=1e-6)
    assert [b["busy_seconds"] for b in result["buckets"]] == [10, 20]
    assert [b["waiting_seconds"] for b in result["buckets"]] == [10, 10]
    assert result["robots"][0]["wait_ratio"] == result["totals"]["wait_ratio"]


def test_closed_future_end_is_clipped_and_does_not_require_end_in_period(events):
    record(events, "robot.usage", 100, status="working", seconds=100)
    record(events, "traffic.wait", 10, job_id="a", phase="at_wait")
    record(events, "traffic.wait_end", 90, job_id="a", seconds=80, phase="at_wait")
    out = kpi.compute(events, "hq", T+20, T+30)["totals"]
    assert (out["waiting_seconds"], out["busy_seconds"], out["wait_ratio"]) == (10, 10, 1)


def test_old_closed_wait_does_not_reopen_in_new_period(events):
    record(events, "traffic.wait", 1, job_id="a", phase="at_wait")
    record(events, "traffic.wait_end", 2, job_id="a", seconds=1, phase="at_wait")
    record(events, "robot.usage", 100, status="working", seconds=100)
    assert kpi.compute(events, "hq", T+30, T+50)["totals"]["waiting_seconds"] == 0


def test_open_wait_uses_read_only_usage_snapshot(events):
    record(events, "traffic.wait", 25, job_id="a", phase="at_wait")
    snapshot = [{"id": 0, "ts": T+50, "kind": "robot.usage", "site_id": "hq", "robot_id": "R1",
                 "job_id": None, "data": {"status": "working", "seconds": 50}}]
    first = kpi.compute(events, "hq", T, T+50, usage_snapshot=snapshot)
    second = kpi.compute(events, "hq", T, T+50, usage_snapshot=snapshot)
    assert first == second
    assert first["totals"]["wait_ratio"] == .5
    assert len(events.query()) == 1


def test_approach_is_excluded_and_overlapping_waits_are_union(events):
    record(events, "robot.usage", 100, status="working", seconds=100)
    record(events, "traffic.wait", 0, job_id="a", phase="approach")
    record(events, "traffic.wait_end", 20, job_id="a", seconds=20, phase="approach")
    record(events, "traffic.wait", 20, job_id="a", phase="at_wait")
    record(events, "traffic.wait", 30, job_id="b", phase="floor")
    record(events, "traffic.wait_end", 60, job_id="a", seconds=40, phase="at_wait")
    record(events, "traffic.wait_end", 70, job_id="b", seconds=40, phase="floor")
    total = kpi.compute(events, "hq", T, T+100)["totals"]
    assert total["traffic_wait_total"] == 80  # 기존 종료 이벤트 집계는 보존
    assert total["waiting_seconds"] == 50 and total["wait_ratio"] == .5


def test_fleet_ratio_uses_sum_of_robot_time_not_wall_time(events):
    for robot in ("R1", "R2"):
        record(events, "robot.usage", 100, robot, status="working", seconds=100)
    record(events, "traffic.wait_end", 100, seconds=100, phase="at_wait")
    total = kpi.compute(events, "hq", T, T+100)["totals"]
    assert total["busy_seconds"] == 200 and total["wait_ratio"] == .5
    assert kpi.compute(events, "empty", T, T+100)["totals"]["wait_ratio"] is None


def test_overlap_pair_once_and_robot_collision_separately(events):
    record(events, "OVERLAP", 10, None, robots=["R1", "R2"])
    record(events, "OVERLAP", 20, None, robots=["R1", "R2"])
    record(events, "robot.error", 30, error_type="COLLISION")
    record(events, "robot.error", 31, error_type="MOTOR")
    events.record("OVERLAP", site_id="other", ts=T+30, robots=["R1", "R2"])
    result = kpi.compute(events, "hq", T, T+40)
    assert result["totals"]["overlaps"] == 2
    assert result["totals"]["collisions"] == 1
    assert {r["robot_id"]: r["overlaps"] for r in result["robots"]} == {"R1": 2, "R2": 2}


def test_v071_overlap_and_legacy_history_count_new_episodes_not_end(events):
    record(events, "OVERLAP", 10, None, robots=["R1", "R2"], map_id="m")
    record(events, "traffic.overlap", 20, None, robots=["R1", "R2"], map_uid="m")
    record(events, "traffic.overlap_end", 25, None, robots=["R1", "R2"], seconds=5)
    record(events, "traffic.overlap", 30, None, robots=["R1", "R2"], map_uid="other")
    out = kpi.compute(events, "hq", T, T+40, robot_ids={"R1", "R2"}, job_ids=set(), map_id="m")
    assert out["totals"]["overlaps"] == 2
    assert {r["robot_id"]:r["overlaps"] for r in out["robots"]} == {"R1":2,"R2":2}


@pytest.mark.parametrize("start,end", [(math.nan, 1), (0, math.inf), (-math.inf, 1)])
def test_nonfinite_period_is_rejected(events, start, end):
    with pytest.raises(ValueError):
        kpi.compute(events, "hq", start, end)


def test_exact_right_boundary_and_run_scope(events):
    record(events, "job.success", 10, job_id="mine", duration=10)
    record(events, "job.success", 11, job_id="other", duration=10)
    record(events, "OVERLAP", 12, None, robots=["R1", "R3"])
    record(events, "OVERLAP", 20, None, robots=["R1", "R2"])
    out = kpi.compute(events, "hq", T, T+20, robot_ids={"R1", "R2"}, job_ids={"mine"})
    assert out["totals"]["completed"] == 1 and out["totals"]["overlaps"] == 0


def test_site_prefix_is_literal_not_sql_wildcard(events):
    events.record("elevator.lease", job_id="h_q-J0001", ts=T+1, waited=10)
    events.record("elevator.lease", job_id="haq-J0001", ts=T+1, waited=100)
    assert kpi.compute(events, "h_q", T, T+10)["totals"]["elevator_wait_total"] == 10


def test_aggregation_is_not_limited_by_event_api_page_size(events):
    for i in range(2005):
        record(events, "OVERLAP", i/100, None, robots=["R1", "R2"])
    assert kpi.compute(events, "hq", T, T+30)["totals"]["overlaps"] == 2005


def test_usage_snapshot_is_read_only_and_flush_does_not_double_count(tmp_path):
    from fms_server.robot_events import RobotEventRecorder
    from fms_server.tests.test_events import _coord
    from common.schemas import RobotState
    events = EventLog(tmp_path / "events")
    registry, fleet, _, coord, online = _coord(tmp_path / "site", None)
    now = [T]
    recorder = RobotEventRecorder(fleet, registry, events, clock=lambda: now[0])
    recorder.start()
    try:
        online(RobotState.BUSY)
        now[0] += 30
        first = recorder.usage_snapshot()
        assert first == recorder.usage_snapshot() and first[0]["data"]["seconds"] == 30
        assert not events.query(kind="robot.usage")
        before = kpi.compute(events, "hq", T, T+30, usage_snapshot=first)["totals"]
        online(RobotState.IDLE)
        after = kpi.compute(events, "hq", T, T+30, usage_snapshot=recorder.usage_snapshot())["totals"]
        assert before["busy_seconds"] == after["busy_seconds"] == 30
    finally:
        recorder.stop()
        coord.stop()
        events.stop()
