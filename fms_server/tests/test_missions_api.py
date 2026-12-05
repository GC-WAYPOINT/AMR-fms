"""미션 요청·미리보기 API (FR-U-08, 설계서 API-161·164)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fms_server.main import app
from fms_server.tests.test_missions import Env

BASE = "/api/v1/sites/hq/missions"


@pytest.fixture
def api(tmp_path):
    env = Env(tmp_path)
    with TestClient(app) as client:
        saved = {k: getattr(app.state, k) for k in ("sites", "db", "jobs", "missions")}
        app.state.sites, app.state.db, app.state.jobs, app.state.missions = (
            env.registry, env.db, env.jobs, env.planner)
        try:
            yield client, env
        finally:
            for k, v in saved.items():
                setattr(app.state, k, v)
    env.db.close()


def test_create_supply_mission(api):
    client, env = api
    env.place(("BOX-1", "BOLT", 5, "S1"))
    r = client.post(BASE, json={"mission_type": "SUPPLY", "station": "ST-1", "item_code": "BOLT",
                                "priority": 4, "due_at": "2026-12-15T05:20:00Z"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "IN_PROGRESS" and body["pending_reason"] is None
    assert body["station"] == "ST-1" and body["map_id"] == "f1" and body["priority"] == 4
    assert body["due_at"].startswith("2026-12-15T05:20:00")
    assert body["inbound_count"] == 1 and body["jobs_total"] == 1 and body["jobs_done"] == 0
    job = body["jobs"][0]
    assert job["container_id"] == "BOX-1" and job["from"] == "S1" and job["to"] == "ST-1"
    assert job["status"] == "pending" and job["depends_on"] == []
    assert body["picks"]


def test_exchange_jobs_show_dependency(api):
    client, env = api
    env.place(("BOX-1", "BOLT", 5, "S1"))
    env.at_station("OLD", None, 0, "ST-1")
    body = client.post(BASE, json={"mission_type": "EXCHANGE", "station": "ST-1", "item_code": "BOLT"}).json()
    retrieve, supply = body["jobs"]
    assert retrieve["from"] == "ST-1" and supply["depends_on"] == [retrieve["job_id"]]
    assert supply["status"] == "blocked"


def test_no_stock_is_pending(api):
    client, _ = api
    r = client.post(BASE, json={"mission_type": "SUPPLY", "station": "ST-1", "item_code": "BOLT"})
    assert r.status_code == 201 and r.json()["status"] == "PENDING" and r.json()["pending_reason"] == "NO_STOCK"
    assert r.json()["jobs"] == []


@pytest.mark.parametrize("payload, code", [
    ({"mission_type": "FLY", "station": "ST-1"}, 422),
    ({"mission_type": "SUPPLY", "station": "ST-1"}, 422),                       # 자재 코드 없음
    ({"mission_type": "SUPPLY", "station": "S1", "item_code": "BOLT"}, 422),    # 스테이션 용도 아님
    ({"mission_type": "SUPPLY", "station": "ST-1", "item_code": "BOLT", "priority": 9}, 422),
    ({"mission_type": "SUPPLY", "station": "ST-1", "item_code": "BOLT", "priority": "3"}, 422),
    ({"mission_type": "RETRIEVE", "station": "ST-1"}, 409),                     # 가져갈 컨테이너 없음 (ERR-4013)
])
def test_invalid_requests(api, payload, code):
    client, env = api
    r = client.post(BASE, json=payload)
    assert r.status_code == code, r.text
    assert env.db.query("SELECT COUNT(*) FROM mission")[0][0] == 0


def test_unknown_site_404(api):
    client, _ = api
    assert client.post("/api/v1/sites/nope/missions", json={"mission_type": "SUPPLY", "station": "ST-1"}).status_code == 404


def test_preview_does_not_lock_or_save(api):
    client, env = api
    env.place(("BOX-1", "BOLT", 5, "S1"))
    env.at_station("OLD", None, 0, "ST-1")
    r = client.post(f"{BASE}/preview", json={"mission_type": "EXCHANGE", "station": "ST-1", "item_code": "BOLT"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["feasible"] and body["reason"] is None and body["picks"]
    assert [(s["container_id"], s["from"], s["depends_on"]) for s in body["steps"]] == [("OLD", "ST-1", []), ("BOX-1", "S1", [0])]
    assert env.db.query("SELECT COUNT(*) FROM mission")[0][0] == 0 and env.slot_locks() == {}
    assert env.jobs.list("hq") == []
    r = client.post(f"{BASE}/preview", json={"mission_type": "SUPPLY", "station": "ST-1", "item_code": "NUT"})
    assert r.json() == {"feasible": False, "reason": "NO_STOCK", "picks": r.json()["picks"], "steps": []}
    assert client.post(f"{BASE}/preview", json={"mission_type": "SUPPLY", "station": "S1", "item_code": "BOLT"}).status_code == 422
