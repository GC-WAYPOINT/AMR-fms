"""미션 분해 · 재고 잠금 (FR-S-18, 설계서 UC-S11 · FN-18~21)."""
from __future__ import annotations

import io
import json
import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from common.schemas import ConnectionState
from fms_server.appdb import AppDb
from fms_server.fleet import Fleet
from fms_server.inventory import ContainerRow, InventoryRowsError, InventoryStore
from fms_server.main import app
from fms_server.missions import (
    CONGESTION_LAMBDA, NO_FREE_SLOT, NO_STOCK, QUEUE_SEC, RETRY_SEC, URGENT_TRAVEL_WEIGHT, MissionConflict, MissionError, MissionNotFound, MissionPlanner,
)
from fms_server.sites import SiteRegistry
from fms_server.task import JobStatus, JobStore
from fms_server.tests.factories import make_state

# 10 m × 10 m 맵. 보관 슬롯 S1(가까움)·S2(멂)·S3, 스테이션 ST-1·ST-2, 버퍼 BF-1·BF-2, 그 밖의 용도 P1.
LOCATIONS = [("S1", 2, 1, "storage"), ("S2", 9, 9, "storage"), ("S3", 5, 5, "storage"),
             ("ST-1", 1, 1, "station"), ("ST-2", 9, 1, "station"), ("P1", 1, 9, "parking"),
             ("BF-1", 8, 2, "buffer"), ("BF-2", 2, 6, "buffer")]


class Env:
    def __init__(self, tmp_path):
        self.registry = SiteRegistry(tmp_path)
        self.registry.create_site("hq", "본사")
        stream = io.BytesIO()
        Image.new("L", (100, 100), 255).save(stream, format="PNG")
        files = {"fms_map.json": json.dumps(dict(name="hall", image="grid.png", resolution=.1, origin_x=0, origin_y=0,
                                                  width_px=100, height_px=100)).encode(),
                 "grid.png": stream.getvalue()}
        self.map = self.registry.map_store("hq").ingest_upload("f1", files, activate=True)
        locations = self.registry.location_store("hq")
        for name, x, y, kind in LOCATIONS:
            locations.create(name, "f1", x, y, 0, kind)
        self.db = AppDb(tmp_path)
        self.inventory = InventoryStore(self.db)
        self.inventory.create_item("BOLT", "볼트")
        self.inventory.create_item("NUT", "너트")
        self.jobs = JobStore(tmp_path)
        self.fleet = Fleet()
        self.now = 1000.0
        self.planner = MissionPlanner(self.db, self.registry, self.jobs, self.fleet, threading.RLock(),
                                      clock=lambda: self.now)

    def place(self, *rows):
        """(container_id, item_code 또는 None, qty, location) 을 등록한다."""
        types = {name: kind for name, _, _, kind in LOCATIONS}
        self.inventory.register_containers(
            "hq", [ContainerRow(i, cid, code, qty, loc) for i, (cid, code, qty, loc) in enumerate(rows, 1)], types)

    def robot(self, robot_id, x, y):
        self.registry.register_robot("hq", robot_id, "f1")
        self.fleet.apply_connection(robot_id, ConnectionState.ONLINE)
        self.fleet.apply_state(make_state(robot_id, x=x, y=y, map_id=self.map.map_uid, map_version=self.map.version))

    def container(self, cid):
        return dict(self.db.query("SELECT * FROM container WHERE container_id = ?", (cid,))[0])

    def at_station(self, cid, code, qty, station):
        """스테이션에 컨테이너를 둔다 (등록은 보관 슬롯에만 되므로 그 스테이션을 보관 슬롯으로 속여 등록)."""
        types = {n: k for n, _, _, k in LOCATIONS} | {station: "storage"}
        self.inventory.register_containers("hq", [ContainerRow(1, cid, code, qty, station)], types)

    def dependencies(self):
        return {(j.job_id, d) for j in self.jobs.list("hq") for d in j.depends_on}

    def slot_locks(self):
        return {r[0]: r[1] for r in self.db.query("SELECT location_id, mission_id FROM slot_lock")}


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.db.close()


# -- 공급 -------------------------------------------------------------------

def test_supply_picks_cheapest_container_and_creates_job(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"), ("BOX-3", "NUT", 5, "S3"))
    result = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT", priority=4)
    mission = result["mission"]
    assert result["status"] == mission["status"] == "IN_PROGRESS" and mission["pending_reason"] is None
    assert mission["started_at"] is not None

    picks = mission["picks"]["container"]   # 1·2위 근거 (자재가 다른 BOX-3 은 후보가 아니다)
    assert picks["chosen"]["name"] == "BOX-1" and picks["runner_up"]["name"] == "BOX-2"
    assert picks["candidates"] == 2 and picks["chosen"]["cost"] < picks["runner_up"]["cost"]

    [link] = mission["jobs"]
    job = env.jobs.get(link["job_id"])
    assert link["container_id"] == "BOX-1" and job.auto_assign and job.priority == 4
    assert [c.to_dict() for c in job.commands] == [
        {"type": "pickup", "target": "S1", "duration": 5.0, "params": {"payload_id": "BOX-1"}},
        {"type": "drop", "target": "ST-1", "duration": 5.0, "params": {"payload_id": "BOX-1"}}]
    assert len(job.resolved_steps) == 2   # 게시 시점 좌표 스냅샷

    assert env.container("BOX-1")["reserved_mission_id"] == mission["mission_id"]
    assert env.container("BOX-2")["reserved_mission_id"] is None
    assert env.slot_locks() == {"ST-1": mission["mission_id"]}   # 내려놓을 스테이션도 잡는다


def test_robot_position_changes_choice(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"))
    env.robot("AMR-001", 9, 9)   # 멀리 있는 S2 옆
    env.robot("AMR-002", 9, 8)
    picks = env.planner.create("hq", "SUPPLY", "ST-2", item_code="BOLT")["mission"]["picks"]["container"]
    assert picks["chosen"]["name"] == "BOX-2"


def test_location_queue_adds_cost(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-3", "BOLT", 5, "S3"))
    # S1 로 가는 작업이 3건 밀려 있으면 조금 더 먼 S3 를 고른다
    for _ in range(3):
        env.jobs.create("hq", [{"type": "move", "target": "S1"}])
    picks = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]["picks"]["container"]
    assert picks["chosen"]["name"] == "BOX-3"
    assert picks["runner_up"]["name"] == "BOX-1" and picks["runner_up"]["queue"] == 3 * QUEUE_SEC


@pytest.mark.parametrize("due_in, weight, chosen", [(None, 1.0, "BOX-2"), (2000, 1.0, "BOX-2"), (100, URGENT_TRAVEL_WEIGHT, "BOX-1")])
def test_urgent_due_weights_travel(env, due_in, weight, chosen):
    # S1(가깝지만 대기열 1건, 이동 2초 + 30초) vs S2(멀고 한가함, 이동 약 22.6초)
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"))
    env.jobs.create("hq", [{"type": "move", "target": "S1"}])
    due_at = None if due_in is None else env.now + due_in
    picks = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT", due_at=due_at)["mission"]["picks"]
    assert picks["travel_weight"] == weight and picks["container"]["chosen"]["name"] == chosen   # UC-S11 ③a


def test_congestion_hook_used(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-3", "BOLT", 5, "S3"))
    planner = MissionPlanner(env.db, env.registry, env.jobs, env.fleet, threading.RLock(),
                             congestion=lambda site, map_id, loc: 1.0 if loc == "S1" else 0.0)
    picks = planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]["picks"]["container"]
    s1, s3 = picks["chosen"], picks["runner_up"]   # S1 은 혼잡해도 훨씬 가깝다
    assert s1["name"] == "BOX-1" and s1["congestion"] == pytest.approx(CONGESTION_LAMBDA * s1["travel"])
    assert s3["congestion"] == 0.0


def test_no_stock_stays_pending_and_retries_every_10s(env):
    result = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")
    mission_id = result["mission"]["mission_id"]
    assert result["status"] == "PENDING" and result["reason"] == NO_STOCK
    assert result["mission"]["pending_reason"] == NO_STOCK and result["mission"]["jobs"] == []
    assert env.jobs.list("hq") == []

    env.place(("BOX-1", "BOLT", 5, "S1"))
    env.planner.tick()                       # 첫 tick 은 바로 돈다
    assert env.planner.get(mission_id)["status"] == "IN_PROGRESS"


def test_tick_waits_retry_interval(env):
    mission_id = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]["mission_id"]
    env.planner.tick()                       # 재고 없음 — 다음 시도는 10초 뒤
    env.place(("BOX-1", "BOLT", 5, "S1"))
    env.now += RETRY_SEC - 1
    env.planner.tick()
    assert env.planner.get(mission_id)["status"] == "PENDING"
    env.now += 1
    env.planner.tick()
    assert env.planner.get(mission_id)["status"] == "IN_PROGRESS"


def test_supply_station_occupied_or_locked(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"), ("EMPTY-1", None, 0, "S3"))
    first = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")
    second = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")   # 첫 미션이 스테이션을 잡았다
    assert first["status"] == "IN_PROGRESS"
    assert second["status"] == "PENDING" and second["reason"] == NO_FREE_SLOT
    assert env.container("BOX-2")["reserved_mission_id"] is None

    env.inventory.unlock(first["mission"]["mission_id"])
    # 스테이션에 자재가 남은 박스가 있으면 자리가 없다 (빈 박스만 회수를 붙인다)
    env.at_station("FULL", "NUT", 3, "ST-2")
    third = env.planner.create("hq", "SUPPLY", "ST-2", item_code="BOLT")
    assert third["status"] == "PENDING" and third["reason"] == NO_FREE_SLOT
    assert env.container("FULL")["reserved_mission_id"] is None


def test_supply_with_empty_box_at_station_retrieves_first(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    env.at_station("EMPTY-9", None, 0, "ST-2")
    result = env.planner.create("hq", "SUPPLY", "ST-2", item_code="BOLT")
    mission = result["mission"]
    assert result["status"] == "IN_PROGRESS"
    retrieve, supply = (env.jobs.get(j["job_id"]) for j in mission["jobs"])
    assert [(c.kind, c.target) for c in retrieve.commands] == [("pickup", "ST-2"), ("drop", "BF-1")]
    assert [(c.kind, c.target) for c in supply.commands] == [("pickup", "S1"), ("drop", "ST-2")]
    assert retrieve.status == JobStatus.PENDING and supply.status == JobStatus.BLOCKED and supply.auto_assign
    assert env.dependencies() == {(supply.job_id, retrieve.job_id)}
    assert mission["picks"]["retrieve"]["slot"]["chosen"]["name"] == "BF-1"


# -- 반환 -------------------------------------------------------------------

def test_return_picks_nearest_free_storage_slot(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    types = {n: k for n, _, _, k in LOCATIONS} | {"ST-2": "storage"}
    env.inventory.register_containers("hq", [ContainerRow(1, "BOX-9", "NUT", 2, "ST-2")], types)
    result = env.planner.create("hq", "RETURN", "ST-2")
    mission = result["mission"]
    assert result["status"] == "IN_PROGRESS"
    slot = mission["picks"]["slot"]
    # S1 은 차 있어 후보가 아니고, ST-2(9,1) 에서 가까운 S3(5,5) 가 S2(9,9) 보다 앞선다
    assert slot["candidates"] == 2 and slot["chosen"]["name"] == "S3" and slot["runner_up"]["name"] == "S2"
    job = env.jobs.get(mission["jobs"][0]["job_id"])
    assert [(c.kind, c.target) for c in job.commands] == [("pickup", "ST-2"), ("drop", "S3")]
    assert env.container("BOX-9")["reserved_mission_id"] == mission["mission_id"]
    assert env.slot_locks() == {"S3": mission["mission_id"]}

    # 잠긴 슬롯에는 다른 컨테이너를 등록할 수 없다
    with pytest.raises(InventoryRowsError) as err:
        env.place(("BOX-X", "BOLT", 1, "S3"))
    assert "잠근 슬롯" in err.value.errors[0]["reason"]


def test_return_without_free_slot_is_pending(env):
    env.place(("A", "BOLT", 1, "S1"), ("B", "BOLT", 1, "S2"), ("C", "BOLT", 1, "S3"))
    types = {n: k for n, _, _, k in LOCATIONS} | {"ST-1": "storage"}
    env.inventory.register_containers("hq", [ContainerRow(1, "BOX-9", None, 0, "ST-1")], types)
    result = env.planner.create("hq", "RETURN", "ST-1")
    assert result["status"] == "PENDING" and result["reason"] == NO_FREE_SLOT
    assert env.container("BOX-9")["reserved_mission_id"] is None and env.slot_locks() == {}


# -- 회수 -------------------------------------------------------------------

def test_retrieve_picks_nearest_free_buffer(env):
    env.at_station("BOX-9", "NUT", 2, "ST-2")
    result = env.planner.create("hq", "RETRIEVE", "ST-2")
    mission = result["mission"]
    assert result["status"] == "IN_PROGRESS"
    slot = mission["picks"]["slot"]
    # ST-2(9,1) 에서 BF-1(8,2) 이 BF-2(2,6) 보다 가깝다. 보관 슬롯은 후보가 아니다
    assert slot["candidates"] == 2 and slot["chosen"]["name"] == "BF-1" and slot["runner_up"]["name"] == "BF-2"
    [link] = mission["jobs"]
    job = env.jobs.get(link["job_id"])
    assert link["container_id"] == "BOX-9" and job.auto_assign
    assert [(c.kind, c.target) for c in job.commands] == [("pickup", "ST-2"), ("drop", "BF-1")]
    assert env.container("BOX-9")["reserved_mission_id"] == mission["mission_id"]
    assert env.slot_locks() == {"BF-1": mission["mission_id"]}


def test_retrieve_without_free_buffer_is_pending(env):
    env.at_station("BOX-9", None, 0, "ST-1")
    env.at_station("BOX-8", None, 0, "BF-1")
    env.at_station("BOX-7", None, 0, "BF-2")
    result = env.planner.create("hq", "RETRIEVE", "ST-1")
    assert result["status"] == "PENDING" and result["reason"] == NO_FREE_SLOT
    assert env.container("BOX-9")["reserved_mission_id"] is None and env.slot_locks() == {}


# -- 교체 -------------------------------------------------------------------

def test_exchange_retrieves_then_supplies(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"))
    env.at_station("OLD", "BOLT", 1, "ST-1")   # 자재가 남아 있어도 교체는 회수한다
    result = env.planner.create("hq", "EXCHANGE", "ST-1", item_code="BOLT", priority=5)
    mission = result["mission"]
    assert result["status"] == "IN_PROGRESS"
    assert [(j["seq"], j["container_id"]) for j in mission["jobs"]] == [(1, "OLD"), (2, "BOX-1")]
    retrieve, supply = (env.jobs.get(j["job_id"]) for j in mission["jobs"])
    assert [(c.kind, c.target) for c in retrieve.commands] == [("pickup", "ST-1"), ("drop", "BF-2")]
    assert [(c.kind, c.target) for c in supply.commands] == [("pickup", "S1"), ("drop", "ST-1")]
    assert retrieve.status == JobStatus.PENDING and supply.status == JobStatus.BLOCKED   # 공급은 회수가 끝나야 풀린다
    assert retrieve.priority == supply.priority == 5
    assert env.dependencies() == {(supply.job_id, retrieve.job_id)}
    mid = mission["mission_id"]
    assert env.container("OLD")["reserved_mission_id"] == env.container("BOX-1")["reserved_mission_id"] == mid
    assert env.slot_locks() == {"BF-2": mid, "ST-1": mid}
    picks = mission["picks"]
    assert picks["container"]["chosen"]["name"] == "BOX-1" and picks["retrieve"]["container"]["chosen"]["name"] == "OLD"


def test_exchange_on_empty_station_only_supplies(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    mission = env.planner.create("hq", "EXCHANGE", "ST-1", item_code="BOLT")["mission"]
    [link] = mission["jobs"]
    assert link["container_id"] == "BOX-1" and env.jobs.get(link["job_id"]).auto_assign
    assert "retrieve" not in mission["picks"] and env.dependencies() == set()


@pytest.mark.parametrize("stock, buffers_full, reason", [(False, False, NO_STOCK), (True, True, NO_FREE_SLOT)])
def test_exchange_pending_locks_nothing(env, stock, buffers_full, reason):
    if stock:
        env.place(("BOX-1", "BOLT", 5, "S1"))
    if buffers_full:
        env.at_station("B1", None, 0, "BF-1")
        env.at_station("B2", None, 0, "BF-2")
    env.at_station("OLD", None, 0, "ST-1")
    result = env.planner.create("hq", "EXCHANGE", "ST-1", item_code="BOLT")
    assert result["status"] == "PENDING" and result["reason"] == reason
    assert env.slot_locks() == {} and env.jobs.list("hq") == []
    assert env.db.query("SELECT COUNT(*) FROM container WHERE reserved_mission_id IS NOT NULL")[0][0] == 0


# -- 잠금 · 미리보기 · 실패 ----------------------------------------------------

def test_lock_conflict_picks_next_candidate(env, monkeypatch):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"))
    real, calls = env.planner._inventory.lock, []

    def first_fails(mission_id, site_id, containers, slots):
        calls.append(list(containers))
        return False if len(calls) == 1 else real(mission_id, site_id, containers, slots)

    monkeypatch.setattr(env.planner._inventory, "lock", first_fails)
    result = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")
    assert calls == [["BOX-1"], ["BOX-2"]]   # 먼저 잡힌 것은 빼고 다시 고른다 (UC-S11 ④a)
    assert result["status"] == "IN_PROGRESS" and result["mission"]["jobs"][0]["container_id"] == "BOX-2"


def test_inventory_lock_is_all_or_nothing(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"))
    with env.db.transaction() as conn:
        a = conn.execute("INSERT INTO mission (site_id, map_id, mission_type, station_location_id, status)"
                         " VALUES ('hq', 'f1', 'SUPPLY', 'ST-1', 'PENDING')").lastrowid
        b = conn.execute("INSERT INTO mission (site_id, map_id, mission_type, station_location_id, status)"
                         " VALUES ('hq', 'f1', 'SUPPLY', 'ST-2', 'PENDING')").lastrowid
    assert env.inventory.lock(a, "hq", ["BOX-1"], ["ST-1"])
    assert not env.inventory.lock(b, "hq", ["BOX-2"], ["ST-1"])     # 슬롯이 이미 잡혀 있다
    assert env.container("BOX-2")["reserved_mission_id"] is None     # 컨테이너도 되돌려진다
    assert not env.inventory.lock(b, "hq", ["BOX-1"], [])
    env.inventory.unlock(a)
    assert env.container("BOX-1")["reserved_mission_id"] is None and env.slot_locks() == {}


def test_dry_run_locks_nothing(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    with env.db.transaction() as conn:
        mission_id = conn.execute(
            "INSERT INTO mission (site_id, map_id, mission_type, item_id, station_location_id, status)"
            " VALUES ('hq', 'f1', 'SUPPLY', 1, 'ST-1', 'PENDING')").lastrowid
    preview = env.planner.decompose(mission_id, dry_run=True)
    assert preview["status"] == "PREVIEW" and preview["picks"]["container"]["chosen"]["name"] == "BOX-1"
    assert preview["steps"][0]["pick"] == "S1" and preview["steps"][0]["drop"] == "ST-1"
    assert env.container("BOX-1")["reserved_mission_id"] is None and env.slot_locks() == {}
    assert env.jobs.list("hq") == [] and env.planner.get(mission_id)["status"] == "PENDING"


def test_job_creation_failure_releases_locks(env, monkeypatch):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    monkeypatch.setattr(env.jobs, "create", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("디스크 오류")))
    with pytest.raises(RuntimeError):
        env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")
    assert env.container("BOX-1")["reserved_mission_id"] is None and env.slot_locks() == {}
    [row] = env.db.query("SELECT status FROM mission")
    assert row[0] == "PENDING"   # 다음 tick 에서 다시 시도한다


def test_second_job_failure_removes_first_job(env, monkeypatch):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    env.at_station("OLD", None, 0, "ST-1")
    real, calls = env.jobs.create, []

    def second_fails(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("디스크 오류")
        return real(*args, **kwargs)

    monkeypatch.setattr(env.jobs, "create", second_fails)
    with pytest.raises(RuntimeError):
        env.planner.create("hq", "EXCHANGE", "ST-1", item_code="BOLT")
    assert len(calls) == 2 and env.jobs.list("hq") == []   # 회수 작업만 남아 배정되는 일이 없다
    assert env.slot_locks() == {} and env.container("OLD")["reserved_mission_id"] is None


def test_link_failure_removes_jobs_and_locks(env, monkeypatch):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    monkeypatch.setattr(env.planner, "_link", lambda *a: (_ for _ in ()).throw(RuntimeError("DB 오류")))
    with pytest.raises(RuntimeError):
        env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")
    assert env.jobs.list("hq") == []   # 미션과 연결되지 않은 작업이 남지 않는다
    assert env.container("BOX-1")["reserved_mission_id"] is None and env.slot_locks() == {}


def test_decompose_only_pending(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    mission_id = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]["mission_id"]
    with pytest.raises(MissionConflict):
        env.planner.decompose(mission_id)
    with pytest.raises(MissionNotFound):
        env.planner.get(999)


@pytest.mark.parametrize("args, kwargs, message", [
    (("hq", "MOVE", "ST-1"), {}, "알 수 없는 미션 유형"),
    (("hq", "RETRIEVE", "ST-1"), {}, "가져갈 컨테이너가 없다"),
    (("hq", "EXCHANGE", "ST-1"), {}, "자재 코드가 필요"),
    (("hq", "SUPPLY", "ST-1"), {"item_code": "BOLT", "priority": 6}, "우선순위"),
    (("hq", "SUPPLY", "ST-1"), {"item_code": "BOLT", "priority": True}, "우선순위"),
    (("hq", "SUPPLY", "ST-1"), {"item_code": "BOLT", "due_at": "내일"}, "납기"),
    (("hq", "SUPPLY", "NOPE"), {"item_code": "BOLT"}, "없는 스테이션"),
    (("hq", "SUPPLY", "S1"), {"item_code": "BOLT"}, "스테이션 용도가 아니다"),
    (("hq", "SUPPLY", "ST-1"), {}, "자재 코드가 필요"),
    (("hq", "SUPPLY", "ST-1"), {"item_code": "GHOST"}, "등록되지 않은 자재"),
    (("hq", "RETURN", "ST-1"), {}, "가져갈 컨테이너가 없다"),
])
def test_create_validation(env, args, kwargs, message):
    with pytest.raises(MissionError, match=message):
        env.planner.create(*args, **kwargs)
    assert env.db.query("SELECT COUNT(*) FROM mission")[0][0] == 0


def test_lifespan_registers_retry_tick():
    with TestClient(app):
        assert isinstance(app.state.missions, MissionPlanner)
        assert ("missions", app.state.missions.tick) in app.state.allocator.ticks
