"""재고 추적 · 미션 상태 (FR-S-19, 설계서 6.2-25 · 6.2-26 · FN-26).

PICK·DROP 완료 보고로 컨테이너 위치(location ↔ 로봇)를 바꾸고 이력을 남긴다. 같은 보고를 다시 받아도 결과가 같다.
미션 작업이 모두 success 면 COMPLETED·잠금 해제, 실패·취소면 정책에 따라 ON_HOLD 또는 FAILED.
"""
from __future__ import annotations

import pytest

from common.schemas import ActionProgress, ActionStatus, RobotState
from fms_server import task
from fms_server.appdb import AppDb
from fms_server.main import app
from fms_server.missions import MissionPlanner
from fms_server.task import JobStatus
from fms_server.inventory import ContainerRow
from fms_server.tests.test_missions import Env
from fms_server.tests.test_presets_allocator import env  # noqa: F401  (fixture)


class Events:
    def __init__(self):
        self.seen = []

    def record(self, kind, *, severity="info", **data):
        self.seen.append((kind, severity, data))

    def kinds(self):
        return [k for k, _, _ in self.seen]


@pytest.fixture
def inv(tmp_path):
    e = Env(tmp_path)
    e.events = Events()
    e.planner._events = e.events
    yield e
    e.db.close()


def logs(inv, cid):
    return [tuple(r) for r in inv.db.query(
        "SELECT event, from_place, to_place FROM inventory_log WHERE container_id = ? ORDER BY log_id", (cid,))]


def run(inv, job_id, robot="AMR-001"):
    """로봇이 작업의 명령을 모두 끝냈다고 보고한 것처럼: 명령마다 리스너 → success → 종료 리스너."""
    job = inv.jobs.get(job_id)
    job.robot_id, job.status = robot, JobStatus.WORKING
    for i, command in enumerate(job.commands):
        inv.planner.on_command_done(job, i, command)
    finish(inv, job_id, JobStatus.SUCCESS)


def finish(inv, job_id, status):
    job = inv.jobs.get(job_id)
    job.status = status
    inv.jobs.save(job)
    inv.planner.on_job_finished(job)


def mission_status(inv, mission_id):
    return inv.planner.get(mission_id)["status"]


# -- InventoryStore (FN-26) ------------------------------------------------------

def test_pick_and_drop_move_container_and_log(inv):
    inv.place(("BOX-1", "BOLT", 5, "S1"))
    store = inv.inventory
    assert store.apply_pick("hq", "BOX-1", "AMR-001", "S1", "hq-J0001") is None
    row = inv.container("BOX-1")
    assert row["location_id"] is None and row["robot_id"] == "AMR-001" and row["status"] == "IN_TRANSIT"
    assert store.apply_pick("hq", "BOX-1", "AMR-001", "S1") is None   # 같은 보고를 다시 받아도 그대로
    assert store.apply_drop("hq", "BOX-1", "AMR-001", "ST-1", "station", "hq-J0001") is None
    row = inv.container("BOX-1")
    assert row["location_id"] == "ST-1" and row["robot_id"] is None and row["status"] == "AT_STATION"
    assert store.apply_drop("hq", "BOX-1", "AMR-001", "ST-1", "station") is None
    assert logs(inv, "BOX-1") == [("REGISTER", None, "S1"), ("PICK", "S1", "AMR-001"), ("DROP", "AMR-001", "ST-1")]


@pytest.mark.parametrize("item, qty, loc_type, status", [
    ("BOLT", 5, "storage", "STORED"), (None, 0, "buffer", "EMPTY"), ("BOLT", 5, "station", "AT_STATION")])
def test_drop_status_by_location(inv, item, qty, loc_type, status):
    inv.place(("BOX-1", item, qty, "S1"))
    inv.inventory.apply_pick("hq", "BOX-1", "AMR-001", "S1")
    inv.inventory.apply_drop("hq", "BOX-1", "AMR-001", "S3", loc_type)
    assert inv.container("BOX-1")["status"] == status


def test_mismatch_reported_but_applied(inv):
    inv.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S3"))
    msg = inv.inventory.apply_pick("hq", "BOX-1", "AMR-001", "S2")       # 기록은 S1
    assert "S1" in msg and inv.container("BOX-1")["robot_id"] == "AMR-001"
    msg = inv.inventory.apply_drop("hq", "BOX-1", "AMR-002", "S3", "storage")   # 든 로봇이 다르고 S3 에 BOX-2
    assert "AMR-001" in msg and "BOX-2" in msg and inv.container("BOX-1")["location_id"] == "S3"
    assert "등록되지 않은" in inv.inventory.apply_pick("hq", "GHOST", "AMR-001", "S1")


def test_lock_and_unlock_are_logged(inv):
    inv.place(("BOX-1", "BOLT", 5, "S1"))
    mission_id = inv.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]["mission_id"]
    inv.inventory.unlock(mission_id)
    assert [e for e, _, _ in logs(inv, "BOX-1")] == ["REGISTER", "LOCK", "UNLOCK"]


# -- 미션 추적 · 상태 ----------------------------------------------------------------

def test_supply_mission_tracks_and_completes(inv):
    inv.place(("BOX-1", "BOLT", 5, "S1"))
    mission = inv.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]
    job_id = mission["jobs"][0]["job_id"]
    run(inv, job_id)
    row = inv.container("BOX-1")
    assert row["location_id"] == "ST-1" and row["status"] == "AT_STATION" and row["reserved_mission_id"] is None
    assert inv.slot_locks() == {}
    m = inv.planner.get(mission["mission_id"])
    assert m["status"] == "COMPLETED" and m["finished_at"] is not None
    assert inv.events.kinds() == ["inventory.picked", "inventory.dropped", "mission.completed"]


def test_exchange_completes_after_both_jobs(inv):
    inv.place(("BOX-1", "BOLT", 5, "S1"))
    inv.at_station("OLD", None, 0, "ST-1")
    mission = inv.planner.create("hq", "EXCHANGE", "ST-1", item_code="BOLT")["mission"]
    retrieve, supply = (j["job_id"] for j in mission["jobs"])
    run(inv, retrieve)
    assert mission_status(inv, mission["mission_id"]) == "IN_PROGRESS"
    assert inv.container("OLD")["location_id"] == "BF-2" and inv.container("OLD")["status"] == "EMPTY"
    assert inv.slot_locks() == {"ST-1": mission["mission_id"]}   # 버퍼 잠금은 DROP 으로 풀리고 스테이션은 남는다
    run(inv, supply, robot="AMR-002")
    assert mission_status(inv, mission["mission_id"]) == "COMPLETED"
    assert inv.container("BOX-1")["location_id"] == "ST-1" and inv.slot_locks() == {}
    assert inv.db.query("SELECT COUNT(*) FROM container WHERE reserved_mission_id IS NOT NULL")[0][0] == 0


def test_failure_holds_mission_and_retry_completes(inv):
    inv.place(("BOX-1", "BOLT", 5, "S1"))
    mission = inv.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]
    job_id = mission["jobs"][0]["job_id"]
    finish(inv, job_id, JobStatus.FAILED)
    assert mission_status(inv, mission["mission_id"]) == "ON_HOLD"   # 기본 정책 HOLD (운영자 확인)
    assert inv.container("BOX-1")["reserved_mission_id"] == mission["mission_id"]   # 잠금 유지
    kind, severity, data = inv.events.seen[-1]
    assert kind == "mission.on_hold" and severity == "warning" and data["alert_key"] == f"M{mission['mission_id']}"

    original = inv.jobs.get(job_id)
    retry = inv.jobs.create("hq", [c.to_dict() for c in original.commands], auto_assign=True, retry_of=job_id)
    run(inv, retry.job_id)   # 재시도 작업은 retry_of 로 원래 미션 자리를 잇는다
    assert mission_status(inv, mission["mission_id"]) == "COMPLETED"
    assert inv.container("BOX-1")["location_id"] == "ST-1"


def test_cascade_policy_fails_mission_and_unlocks(inv, monkeypatch):
    monkeypatch.setattr(task, "DEPENDENCY_FAILURE_POLICY", task.DEPENDENCY_CASCADE)
    inv.place(("BOX-1", "BOLT", 5, "S1"))
    mission = inv.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]
    finish(inv, mission["jobs"][0]["job_id"], JobStatus.CANCELED)
    assert mission_status(inv, mission["mission_id"]) == "FAILED"
    assert inv.container("BOX-1")["reserved_mission_id"] is None and inv.slot_locks() == {}
    assert inv.events.kinds()[-1] == "mission.failed"


def test_payload_outside_inventory_is_ignored(inv):
    job = inv.jobs.create("hq", [{"type": "pickup", "target": "S1", "duration": 5, "params": {"payload_id": "TRAY-9"}}])
    job.robot_id = "AMR-001"
    inv.planner.on_command_done(job, 0, job.commands[0])
    inv.planner.on_job_finished(job)
    assert inv.events.seen == []


def test_mismatch_event_on_mission_job(inv):
    inv.place(("BOX-1", "BOLT", 5, "S1"))
    mission = inv.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]
    job = inv.jobs.get(mission["jobs"][0]["job_id"])
    job.robot_id = "AMR-001"
    with inv.db.transaction() as conn:   # 현장에서 누가 박스를 S2 로 옮겨 둔 상황
        conn.execute("UPDATE container SET location_id = 'S2' WHERE container_id = 'BOX-1'")
    inv.planner.on_command_done(job, 0, job.commands[0])
    kind, severity, data = inv.events.seen[-1]
    assert kind == "inventory.mismatch" and severity == "warning" and data["alert_key"] == "BOX-1"
    assert inv.container("BOX-1")["robot_id"] == "AMR-001"   # 보고대로 반영


# -- 코디네이터 연결 (실제 State 보고 경로) -----------------------------------------------

def test_robot_report_moves_container_through_coordinator(env, tmp_path, monkeypatch):
    c, registry, jobs, coord, mqtt, online = env
    locations = registry.location_store("hq")
    locations.create("S1", "f1", 4, 4, 0, "storage")
    locations.create("ST-1", "f1", 6, 6, 0, "station")
    db = AppDb(tmp_path / "trk")
    planner = MissionPlanner(db, registry, jobs, app.state.fleet, coord.lock, events=Events())
    monkeypatch.setattr(coord, "command_listeners", [planner.on_command_done])
    monkeypatch.setattr(coord, "finish_listeners", [planner.on_job_finished])
    planner._inventory.create_item("BOLT", "볼트")
    planner._inventory.register_containers("hq", [ContainerRow(1, "BOX-1", "BOLT", 5, "S1")], {"S1": "storage"})
    mission = planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]
    job = jobs.get(mission["jobs"][0]["job_id"])
    state = online()
    coord.allocate_pending()
    assert job.status == JobStatus.ASSIGNED
    pick = next(n for n in mqtt.orders[-1].nodes if n.action and n.action.action_type.value == "PICK")
    assert pick.action.payload_id == "BOX-1"
    # PICK action 완료 보고 → 진행률 → 재고 리스너
    state = state.model_copy(update={"state": RobotState.BUSY, "order_id": job.order_id,
                                     "last_node_id": pick.node_id, "last_node_sequence_id": pick.sequence_id,
                                     "action_states": [ActionProgress(action_id=pick.action.action_id,
                                                                      status=ActionStatus.FINISHED)]})
    app.state.fleet.apply_state(state)
    assert tuple(db.query("SELECT robot_id, status FROM container WHERE container_id = 'BOX-1'")[0]) == ("AMR-001", "IN_TRANSIT")
    # 오더를 마치고 IDLE → success. 진행률에 안 잡힌 DROP 도 완료로 알린다
    app.state.fleet.apply_state(state.model_copy(update={"state": RobotState.IDLE, "order_id": None, "action_states": []}))
    assert job.status == JobStatus.SUCCESS
    assert tuple(db.query("SELECT location_id, status FROM container WHERE container_id = 'BOX-1'")[0]) == ("ST-1", "AT_STATION")
    assert planner.get(mission["mission_id"])["status"] == "COMPLETED"
    db.close()


def test_mission_close_is_atomic(inv, monkeypatch):
    inv.place(("BOX-1", "BOLT", 5, "S1"))
    mission = inv.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]
    job = inv.jobs.get(mission["jobs"][0]["job_id"])

    def broken(mission_id, conn=None):
        raise RuntimeError("DB 오류")

    monkeypatch.setattr(inv.planner._inventory, "unlock", broken)
    job.status = JobStatus.SUCCESS
    with pytest.raises(RuntimeError):
        inv.planner.on_job_finished(job)
    assert mission_status(inv, mission["mission_id"]) == "IN_PROGRESS"   # 잠금을 못 풀면 완료로 바꾸지 않는다
