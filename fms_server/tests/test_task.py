"""job (move) — JobStore + JobCoordinator 단위 테스트."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from common.schemas import (
    BatteryInfo,
    BusySubState,
    ConnectionState,
    ErrorInfo,
    ErrorLevel,
    Pose,
    RobotState,
    State,
)
from fms_server.fleet import Fleet
from fms_server.sites import SiteRegistry
from fms_server.task import JobCoordinator, JobError, JobStatus, JobStore, compile_to_order
from fms_server.tests.factories import make_state

VENDOR = Path("maps/641931de9eae7cecb34d5765")


def _vendor_files() -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in VENDOR.iterdir() if p.is_file()}


class FakeMqtt:
    def __init__(self) -> None:
        self.orders = []
        self.instants = []

    def publish_order(self, order) -> None:
        self.orders.append(order)

    def publish_instant(self, action) -> None:
        self.instants.append(action)


@pytest.fixture
def env(tmp_path):
    """hq / floor-1(active) / AMR-001 등록 / location 'dest' + fleet 에 로봇 online."""
    registry = SiteRegistry(tmp_path)
    registry.create_site("hq", "본사")
    result = registry.map_store("hq").ingest_upload("floor-1", _vendor_files(), activate=True)
    version = result.version
    registry.register_robot("hq", "AMR-001", "floor-1")
    registry.location_store("hq").create("dest", "floor-1", 3.0, 4.0, 0.0)
    registry.location_store("hq").create("dest2", "floor-1", 5.0, 6.0, 1.0)

    fleet = Fleet(stale_after=3.0)
    mqtt = FakeMqtt()
    store = JobStore(tmp_path)
    coord = JobCoordinator(fleet, registry, store, mqtt)
    coord.start()

    def robot_online(robot_id="AMR-001", state=RobotState.IDLE, order_id=None, mv=version):
        fleet.apply_connection(robot_id, ConnectionState.ONLINE)
        fleet.apply_state(
            make_state(robot_id, state, order_id=order_id, map_id="floor-1", map_version=mv)
        )

    robot_online()
    yield dict(
        registry=registry, fleet=fleet, mqtt=mqtt, store=store, coord=coord,
        version=version, robot_online=robot_online,
    )
    coord.stop()


# =============================================================================
# JobStore
# =============================================================================

def test_create_job_pending(env):
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    assert job.status == JobStatus.PENDING
    assert job.job_id == "hq-J0001"
    assert len(job.commands) == 1


def test_create_rejects_unknown_command(env):
    with pytest.raises(JobError):
        env["store"].create("hq", [{"type": "fly", "target": "x"}], "AMR-001")
    with pytest.raises(JobError):
        env["store"].create("hq", [{"type": "docking", "target": "x"}], "AMR-001")


def test_create_rejects_empty(env):
    with pytest.raises(JobError):
        env["store"].create("hq", [], "AMR-001")


def test_job_ids_increment_per_site(env):
    a = env["store"].create("hq", [{"type": "move", "target": "dest"}])
    b = env["store"].create("hq", [{"type": "move", "target": "dest"}])
    assert (a.job_id, b.job_id) == ("hq-J0001", "hq-J0002")


def test_persistence_reload(env, tmp_path):
    env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    reloaded = JobStore(tmp_path)
    jobs = reloaded.list("hq")
    assert len(jobs) == 1 and jobs[0].commands[0].target == "dest"


# =============================================================================
# compile_to_order
# =============================================================================

def test_compile_builds_nodes_in_order(env):
    job = env["store"].create(
        "hq",
        [{"type": "move", "target": "dest"}, {"type": "move", "target": "dest2"}],
        "AMR-001",
    )
    job.order_id = job.job_id
    order = compile_to_order(job, env["registry"])
    assert order.robot_id == "AMR-001"
    assert [n.sequence_id for n in order.nodes] == [0, 1]
    assert all(n.released for n in order.nodes)
    assert (order.nodes[0].position.x, order.nodes[0].position.y) == (3.0, 4.0)
    assert order.nodes[1].position.theta == 1.0


def test_compile_rejects_unknown_location(env):
    job = env["store"].create("hq", [{"type": "move", "target": "ghost"}], "AMR-001")
    with pytest.raises(JobError):
        compile_to_order(job, env["registry"])


def test_compile_rejects_wrong_map(env):
    env["registry"].map_store("hq").ingest_upload("floor-2", _vendor_files(), activate=True)
    env["registry"].location_store("hq").create("f2", "floor-2", 1.0, 2.0)
    job = env["store"].create("hq", [{"type": "move", "target": "f2"}], "AMR-001")
    with pytest.raises(JobError):  # 로봇 배정 맵은 floor-1
        compile_to_order(job, env["registry"])


# =============================================================================
# dispatch
# =============================================================================

def test_dispatch_publishes_order_and_goes_working(env):
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    out = env["coord"].dispatch(job.job_id)
    assert out.status == JobStatus.ASSIGNED
    assert len(env["mqtt"].orders) == 1
    assert env["mqtt"].orders[0].order_id == job.job_id
    assert env["mqtt"].orders[0].task_id == job.job_id


def test_dispatch_rejects_busy_robot(env):
    env["robot_online"](state=RobotState.BUSY)
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    with pytest.raises(JobError):
        env["coord"].dispatch(job.job_id)
    assert env["store"].get(job.job_id).status == JobStatus.PENDING


def test_dispatch_rejects_stale_map_version(env):
    env["robot_online"](mv="old000000000")
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    with pytest.raises(JobError):
        env["coord"].dispatch(job.job_id)


def test_dispatch_rejects_unknown_robot_state(env):
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-002")
    with pytest.raises(JobError):
        env["coord"].dispatch(job.job_id)


def test_double_dispatch_rejected(env):
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    env["coord"].dispatch(job.job_id)
    with pytest.raises(JobError):
        env["coord"].dispatch(job.job_id)


# =============================================================================
# 로봇 보고 -> job 상태
# =============================================================================

def _report(fleet, robot_id, *, state, order_id, version, errors=None, last_seq=0):
    fleet.apply_state(
        State(
            header_id=9,
            timestamp=time.time(),
            robot_id=robot_id,
            state=state,
            sub_state=BusySubState.MOVING if state == RobotState.BUSY else None,
            pose=Pose(x=0.0, y=0.0, theta=0.0),
            last_node_id="n0",
            last_node_sequence_id=last_seq,
            order_id=order_id,
            battery=BatteryInfo(charge=80.0),
            map_id="floor-1",
            map_version=version,
            errors=errors or [],
        )
    )


def test_job_succeeds_when_robot_clears_order(env):
    v = env["version"]
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    env["coord"].dispatch(job.job_id)

    _report(env["fleet"], "AMR-001", state=RobotState.BUSY, order_id=job.job_id, version=v)
    assert env["store"].get(job.job_id).status == JobStatus.WORKING
    assert env["store"].get(job.job_id).acknowledged is True

    _report(env["fleet"], "AMR-001", state=RobotState.IDLE, order_id=None, version=v)
    done = env["store"].get(job.job_id)
    assert done.status == JobStatus.SUCCESS
    assert done.done_commands == 1


def test_job_fails_on_fatal_error(env):
    v = env["version"]
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    env["coord"].dispatch(job.job_id)
    _report(env["fleet"], "AMR-001", state=RobotState.BUSY, order_id=job.job_id, version=v)
    _report(
        env["fleet"], "AMR-001", state=RobotState.ERROR, order_id=None, version=v,
        errors=[ErrorInfo(error_type="NO_PATH", level=ErrorLevel.FATAL)],
    )
    done = env["store"].get(job.job_id)
    assert done.status == JobStatus.FAILED
    assert "NO_PATH" in done.error


def test_order_clear_before_ack_does_not_succeed(env):
    """디스패치 직후 로봇이 아직 오더를 못 물었을 때 order_id=None 을 완료로 보면 안 된다."""
    v = env["version"]
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    env["coord"].dispatch(job.job_id)
    _report(env["fleet"], "AMR-001", state=RobotState.IDLE, order_id=None, version=v)
    assert env["store"].get(job.job_id).status == JobStatus.ASSIGNED


# =============================================================================
# cancel
# =============================================================================

def test_cancel_working_publishes_instant(env):
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    env["coord"].dispatch(job.job_id)
    out = env["coord"].cancel(job.job_id)
    assert out.status == JobStatus.CANCELING
    assert len(env["mqtt"].instants) == 1
    assert env["mqtt"].instants[0].action_type.value == "CANCEL_ORDER"


def test_cancel_pending_no_instant(env):
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    env["coord"].cancel(job.job_id)
    assert env["mqtt"].instants == []


def test_cancel_terminal_rejected(env):
    job = env["store"].create("hq", [{"type": "move", "target": "dest"}], "AMR-001")
    env["coord"].cancel(job.job_id)
    with pytest.raises(JobError):
        env["coord"].cancel(job.job_id)


def test_job_store_coalesces_writes_when_persist_delay_is_set(tmp_path, monkeypatch):
    """FMS_JOBS_PERSIST_DELAY 가 있으면 jobs.json 을 바로 쓰지 않고 모아 쓴다. flush 하면 바로 쓴다."""
    import json as _json
    from fms_server.task import JobStore
    monkeypatch.setenv("FMS_JOBS_PERSIST_DELAY", "30")
    (tmp_path / "sites" / "hq").mkdir(parents=True)
    store = JobStore(tmp_path)
    job = store.create("hq", [dict(type="move", target="A")], None)
    path = tmp_path / "sites" / "hq" / "jobs.json"
    assert not path.exists()                      # 아직 안 썼다
    store.flush()
    assert job.job_id in _json.loads(path.read_text())["jobs"]


def test_jobs_json_writer_reloads_and_refreshes_finished_jobs(tmp_path, monkeypatch):
    """jobs.json 은 끝난 작업 조각을 캐시해 쓴다. 다시 읽으면 같고, 끝난 작업을 고쳐 저장하면 파일도 바뀐다."""
    import json as _json
    from fms_server.task import JobStatus, JobStore
    monkeypatch.setenv("FMS_JOBS_PERSIST_DELAY", "30")
    (tmp_path / "sites" / "hq").mkdir(parents=True)
    store = JobStore(tmp_path)
    done = store.create("hq", [dict(type="move", target="A")], None)
    live = store.create("hq", [dict(type="move", target="B")], None)
    done.status = JobStatus.SUCCESS
    store.save(done)
    store.flush()
    path = tmp_path / "sites" / "hq" / "jobs.json"
    data = _json.loads(path.read_text())
    assert data["seq"] == 2 and set(data["jobs"]) == {done.job_id, live.job_id}
    assert data["jobs"][done.job_id]["status"] == "success"
    reloaded = JobStore(tmp_path)
    assert reloaded.get(done.job_id).status == JobStatus.SUCCESS and reloaded.get(live.job_id).status == JobStatus.PENDING
    done.error = "나중에 고친 값"             # 끝난 작업도 save 하면 다시 직렬화된다
    store.save(done)
    store.flush()
    assert _json.loads(path.read_text())["jobs"][done.job_id]["error"] == "나중에 고친 값"
    store.delete(done.job_id)
    store.flush()
    assert done.job_id not in _json.loads(path.read_text())["jobs"]


def test_order_by_wait_defers_jobs_heading_into_predicted_congestion(env, monkeypatch):
    # 오더 분산 (FR-S-15): 예상 대기만큼 늦게 게시된 것으로 보고 줄을 다시 세운다. 우선순위가 먼저, 미루기는 상한까지
    import time
    from datetime import datetime, timezone
    from fms_server import task as task_mod
    store, coord = env["store"], env["coord"]
    first = store.create("hq", [{"type": "move", "target": "dest"}], None, auto_assign=True)    # 혼잡한 쪽
    second = store.create("hq", [{"type": "move", "target": "dest2"}], None, auto_assign=True)  # 한가한 쪽
    urgent = store.create("hq", [{"type": "move", "target": "dest"}], None, auto_assign=True, priority=5)
    waits = {"dest": 90.0, "dest2": 0.0}

    def forecast(job, steps, state):
        return waits[job.commands[0].target], [{"zone_id": "z", "expected_wait_s": waits[job.commands[0].target],
                                                "source": "ai"}]

    monkeypatch.setattr(type(coord.traffic), "job_wait_forecast", lambda self, *a: forecast(*a))
    ordered = coord._order_by_wait([urgent, first, second], time.time())
    assert [j.job_id for j in ordered] == [urgent.job_id, second.job_id, first.job_id]

    waits["dest"] = 10_000.0          # 아주 오래 미룰 예측이어도 상한(ORDER_DEFER_MAX_S)까지만 미룬다
    old = time.time() - task_mod.ORDER_DEFER_MAX_S - 60
    first.created_at = datetime.fromtimestamp(old, timezone.utc).isoformat()
    ordered = coord._order_by_wait([urgent, first, second], time.time())
    assert [j.job_id for j in ordered] == [urgent.job_id, first.job_id, second.job_id]


def test_target_group_picks_cell_at_dispatch(env, tmp_path):
    # 목적지 묶음 (FR-S-15): 게시 때는 첫 칸을 임시로, 배정 때 가까운 칸(distance)을 고른다. 상한이 찬 칸은 뺀다
    from fms_server.target_groups import TargetGroups
    reg, store, coord = env["registry"], env["store"], env["coord"]
    reg.location_store("hq").create("far", "floor-1", 9.0, 9.0, 0.0, "station")
    reg.location_store("hq").create("near", "floor-1", 3.5, 4.0, 0.0, "station")
    store.target_groups = TargetGroups(tmp_path)
    store.target_groups.set_groups("hq", {"drops": ["far", "near"]}, reg.location_store("hq"))
    job = store.create("hq", [{"type": "move", "target": "dest"},
                              {"type": "drop", "target": "group:drops", "duration": 1}], None, auto_assign=True)
    assert job.target_groups == {"1": "drops"} and job.commands[1].target == "far"   # 임시로 첫 칸
    state = env["fleet"].get("AMR-001").state
    coord._bind_targets(job, state)
    assert job.commands[1].target == "near"                       # dest(3, 4) 에서 가까운 칸
    assert job.resolved_steps == [] or job.resolved_steps[1]["pose"]["x"] == 3.5

    other = store.create("hq", [{"type": "drop", "target": "near", "duration": 1}], "AMR-001")
    other.status = JobStatus.WORKING
    coord._allocation = lambda site_id: ("GREEDY", {"default_max_inbound": 1})
    coord._bind_targets(job, state)
    assert job.commands[1].target == "far"                        # near 는 상한(1) 이 찼다

    with pytest.raises(JobError):
        store.create("hq", [{"type": "drop", "target": "group:none", "duration": 1}], None)
