"""재고 수동 보정 · 이력 (FR-A-25, 설계서 API-174 · API-176 · 6.3-21)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fms_server.inventory import InventoryConflict, InventoryError, InventoryNotFound
from fms_server.main import app
from fms_server.tests.test_missions import LOCATIONS, Env

TYPES = {name: kind for name, _, _, kind in LOCATIONS}
BASE = "/api/v1/sites/hq"


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.db.close()


def adjust(env, cid, **kw):
    kw.setdefault("reason", "현장 확인")
    return env.inventory.adjust("hq", cid, location_types=TYPES, **kw)


def test_move_to_empty_slot_and_log(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    result = adjust(env, "BOX-1", location="S2", user_id=None)
    assert result["from"] == {"place": "S1", "status": "STORED"} and result["to"] == {"place": "S2", "status": "STORED"}
    assert env.container("BOX-1")["location_id"] == "S2"
    log = env.db.query("SELECT event, from_place, to_place, reason FROM inventory_log WHERE log_id = ?",
                       (result["log_id"],))[0]
    assert tuple(log) == ("ADJUST", "S1", "S2", "현장 확인")


def test_status_by_destination_and_explicit(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("E-1", None, 0, "S3"))
    assert adjust(env, "BOX-1", location="ST-1")["to"]["status"] == "AT_STATION"
    assert adjust(env, "E-1", status="HOLD")["to"] == {"place": "S3", "status": "HOLD"}
    reason = env.db.query("SELECT reason FROM inventory_log WHERE container_id = 'E-1' AND event = 'ADJUST'")[0][0]
    assert reason == "현장 확인 [상태 EMPTY→HOLD]"
    with pytest.raises(InventoryError, match="STORED"):
        adjust(env, "E-1", status="STORED")


def test_hold_on_robot_needs_location(env):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    with env.db.transaction() as conn:   # 장애로 로봇 위에 남은 컨테이너
        conn.execute("UPDATE container SET location_id = NULL, robot_id = 'AMR-001', status = 'HOLD'")
    with pytest.raises(InventoryError, match="내려놓은 위치"):
        adjust(env, "BOX-1", status="EMPTY")
    result = adjust(env, "BOX-1", location="S2")
    assert result["from"]["place"] == "AMR-001" and env.container("BOX-1")["robot_id"] is None


@pytest.mark.parametrize("case", ["locked", "in_transit", "occupied", "slot_locked"])
def test_conflicts(env, case):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"))
    with env.db.transaction() as conn:
        conn.execute("INSERT INTO mission (mission_id, site_id, map_id, mission_type, station_location_id, status)"
                     " VALUES (7, 'hq', 'f1', 'RETURN', 'ST-1', 'IN_PROGRESS')")
    target = "S3"
    if case == "locked":
        env.inventory.lock(7, "hq", ["BOX-1"])
    elif case == "in_transit":
        env.inventory.apply_pick("hq", "BOX-1", "AMR-001", "S1")
    elif case == "occupied":
        target = "S2"
    else:
        env.inventory.lock(7, "hq", [], ["S3"])
    with pytest.raises(InventoryConflict):
        adjust(env, "BOX-1", location=target)
    assert env.db.query("SELECT COUNT(*) FROM inventory_log WHERE event = 'ADJUST'")[0][0] == 0


@pytest.mark.parametrize("kw, match", [
    ({"location": "S2", "reason": "  "}, "사유"), ({}, "위치나 상태"), ({"location": "NOWHERE"}, "없는 location"), ({"location": "P1"}, "두는 자리"),
    ({"status": "IN_TRANSIT"}, "IN_TRANSIT"), ({"status": "LOST"}, "알 수 없는 상태")])
def test_invalid(env, kw, match):
    env.place(("BOX-1", "BOLT", 5, "S1"))
    with pytest.raises(InventoryError, match=match):
        adjust(env, "BOX-1", **kw)
    with pytest.raises(InventoryNotFound):
        adjust(env, "GHOST", location="S2")


def test_list_logs_filters(env):
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"))
    adjust(env, "BOX-1", location="S3")
    page = env.inventory.list_logs("hq")
    assert page["total"] == 3 and page["items"][0]["event"] == "ADJUST"
    assert env.inventory.list_logs("hq", container_id="BOX-2")["total"] == 1
    assert env.inventory.list_logs("hq", event="ADJUST")["items"][0]["to_place"] == "S3"
    assert env.inventory.list_logs("other")["total"] == 0
    assert env.inventory.list_logs("hq", size=1, page=2)["items"][0]["event"] == "REGISTER"
    with pytest.raises(InventoryError):
        env.inventory.list_logs("hq", event="MOVE")


# -- REST --------------------------------------------------------------------

@pytest.fixture
def api(env):
    with TestClient(app) as client:
        saved = {k: getattr(app.state, k) for k in ("sites", "db")}
        app.state.sites, app.state.db = env.registry, env.db
        seen = []
        real = app.state.events.record
        app.state.events.record = lambda kind, **kw: (seen.append((kind, kw)), real(kind, **kw))
        try:
            yield client, env, seen
        finally:
            app.state.events.record = real
            for k, v in saved.items():
                setattr(app.state, k, v)


def test_rest_adjust_and_logs(api):
    client, env, seen = api
    env.place(("BOX-1", "BOLT", 5, "S1"), ("BOX-2", "BOLT", 5, "S2"))
    r = client.patch(f"{BASE}/containers/BOX-1", json={"location": "S3", "reason": "수동 이동"})
    assert r.status_code == 200, r.text
    assert r.json()["to"] == {"place": "S3", "status": "STORED"}
    assert seen[-1][0] == "inventory.adjusted" and seen[-1][1]["container_id"] == "BOX-1"
    assert client.patch(f"{BASE}/containers/BOX-1", json={"location": "S2", "reason": "x"}).status_code == 409
    assert client.patch(f"{BASE}/containers/BOX-1", json={"location": "S2"}).status_code == 422   # 사유 필수
    assert client.patch(f"{BASE}/containers/GHOST", json={"location": "BF-1", "reason": "x"}).status_code == 404
    assert client.patch("/api/v1/sites/nope/containers/BOX-1", json={"location": "BF-1", "reason": "x"}).status_code == 404

    r = client.get(f"{BASE}/inventory/logs", params={"event": "ADJUST"})
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["from"] == "S1" and item["to"] == "S3" and item["reason"] == "수동 이동" and item["ts"].startswith("20")
    assert client.get(f"{BASE}/inventory/logs", params={"from": "2000-01-01T00:00:00Z"}).json()["total"] == 3
    assert client.get(f"{BASE}/inventory/logs", params={"to": "2000-01-01T00:00:00Z"}).json()["total"] == 0
    assert client.get(f"{BASE}/inventory/logs", params={"event": "MOVE"}).status_code == 422


def test_rest_slots(api):
    client, env, _ = api
    env.place(("BOX-1", "BOLT", 5, "S1"))
    mission = env.planner.create("hq", "SUPPLY", "ST-1", item_code="BOLT")["mission"]
    saved = app.state.jobs
    app.state.jobs = env.jobs
    try:
        r = client.get(f"{BASE}/inventory/slots")
    finally:
        app.state.jobs = saved
    assert r.status_code == 200, r.text
    slots = {s["name"]: s for s in r.json()["items"]}
    assert set(slots) == {"S1", "S2", "S3", "ST-1", "ST-2", "BF-1", "BF-2"}   # 주차 위치(P1) 제외
    job_id = mission["jobs"][0]["job_id"]
    assert slots["S1"] == {"name": "S1", "role": "storage", "map_id": "f1", "container_id": "BOX-1",
                                "item_code": "BOLT", "qty": 5, "status": "STORED",
                                "reserved_mission_id": mission["mission_id"], "reserved_job_id": job_id}
    assert slots["ST-1"]["reserved_mission_id"] == mission["mission_id"] and slots["ST-1"]["container_id"] is None
    assert slots["S2"]["container_id"] is None and slots["S2"]["reserved_job_id"] is None
    assert client.get(f"{BASE}/inventory/slots", params={"map_id": "other"}).json()["items"] == []
    assert client.get("/api/v1/sites/nope/inventory/slots").status_code == 404
