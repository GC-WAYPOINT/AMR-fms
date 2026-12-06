"""FR-A-22 장애 주입 — API-067 (POST /robots/{id}/faults), 진행 중 목록, fault.injected/cleared 이벤트."""
from __future__ import annotations

import pytest

from common.schemas import ConnectionState, InstantActionType
from fms_server.auth import required_role
from fms_server.events import EventLog
from fms_server.faults import FaultError, FaultManager, build_params
from fms_server.main import app
from fms_server.mqtt_client import send_instant
from fms_server.tests.test_presets_allocator import BASE, env, preset  # noqa: F401  (fixture)

URL = "/api/v1/robots/{}/faults"


# -- 값 검사 -------------------------------------------------------------------

def test_build_params_defaults_and_ranges():
    assert build_params("SPEED_DEGRADE").params == {"fault": "SPEED_DEGRADE", "factor": 0.6}
    r = build_params("STALL", prob=0.2, ramp_sec=5, duration_sec=60)
    assert r.params == {"fault": "STALL", "prob": 0.2, "stall_sec": 2.0, "ramp_sec": 5.0, "duration_sec": 60.0}
    assert build_params("FATAL").params == {"fault": "INJECTED_FATAL"}
    assert build_params("FATAL", error_type="MOTOR_FAIL").params == {"fault": "MOTOR_FAIL"}
    assert build_params("CLEAR").params == {}
    assert build_params("CLEAR", target="POSE_NOISE").params == {"fault": "POSE_NOISE"}


@pytest.mark.parametrize("fault, kwargs, message", [
    ("SPEED_DEGRADE", {"factor": 1.5}, "0 초과 1 이하"),
    ("BATTERY_DRAIN", {"factor": 0.5}, "1~20"),
    ("POSE_NOISE", {"sigma": 6}, "0~5"),
    ("STALL", {"stall_sec": 0}, "0 보다"),
    ("SPEED_DEGRADE", {"sigma": 0.3}, "쓰지 않는다"),
    ("SPEED_DEGRADE", {"duration_sec": -1}, "0~86400"),
    ("FATAL", {"error_type": "STALL"}, "점진 이상"),
    ("JUMP", {}, "알 수 없는"),
])
def test_build_params_rejects(fault, kwargs, message):
    with pytest.raises(FaultError, match=message):
        build_params(fault, **kwargs)


def test_faults_path_is_admin_only():
    assert required_role("POST", "/api/v1/robots/AMR-001/faults") == "admin"
    assert required_role("GET", "/api/v1/robots/faults") == "admin"
    assert required_role("GET", "/api/v1/robots/AMR-001") == "viewer"


# -- 관리자 로직 ---------------------------------------------------------------

class _Sent:
    def __init__(self, action_id):
        self.action_id = action_id


@pytest.fixture
def manager():
    sent, events, now = [], [], [1000.0]

    def send(robot_id, kind, params):
        sent.append((robot_id, kind, params))
        return _Sent(f"A{len(sent)}")

    def record(kind, **fields):
        events.append((kind, fields))

    return FaultManager(send, record, clock=lambda: now[0]), sent, events, now


def test_duration_expires_with_cleared_event(manager):
    m, sent, events, now = manager
    out = m.apply("R1", build_params("SPEED_DEGRADE", factor=0.5, duration_sec=30), site_id="hq", actor="admin")
    assert out["fault_id"] == "F-0001" and sent[-1][1] == InstantActionType.INJECT_FAULT
    assert events[-1][0] == "fault.injected" and events[-1][1]["fault_id"] == "F-0001"
    assert m.active()[0]["remaining_sec"] == 30.0
    now[0] += 29
    m.tick()
    assert len(m.active()) == 1
    now[0] += 1
    m.tick()
    assert m.active() == []
    assert events[-1][0] == "fault.cleared" and events[-1][1]["reason"] == "EXPIRED"


def test_same_type_replaces_and_clear_target(manager):
    m, sent, events, _ = manager
    m.apply("R1", build_params("STALL"))
    m.apply("R1", build_params("STALL", prob=0.5))          # 로봇이 덮어쓴다 → 앞의 것은 REPLACED
    m.apply("R1", build_params("POSE_NOISE"))
    assert [e[1].get("reason") for e in events if e[0] == "fault.cleared"] == ["REPLACED"]
    assert sorted(f["fault"] for f in m.active()) == ["POSE_NOISE", "STALL"]
    out = m.apply("R1", build_params("CLEAR", target="STALL"))
    assert sent[-1][1] == InstantActionType.CLEAR_FAULT and sent[-1][2] == {"fault": "STALL"}
    assert out["cleared"] == ["F-0002"] and out["fault_id"] == "F-0002"
    assert [f["fault"] for f in m.active()] == ["POSE_NOISE"]
    out = m.apply("R1", build_params("CLEAR"))
    assert out["cleared"] == ["F-0003"] and m.active() == []


def test_fatal_is_not_kept_active(manager):
    m, sent, events, _ = manager
    out = m.apply("R1", build_params("FATAL", error_type="MOTOR_FAIL"))
    assert out["fault_id"] == "F-0001" and sent[-1][2] == {"fault": "MOTOR_FAIL"}
    assert m.active() == [] and events[-1][1]["fault"] == "FATAL"


# -- API ------------------------------------------------------------------------

@pytest.fixture
def faults_api(env, tmp_path):
    c, registry, jobs, coord, mqtt, online = env
    app.state.mqtt = mqtt
    events = EventLog(tmp_path / "fault-events")
    app.state.events = events
    app.state.faults = FaultManager(lambda rid, kind, params: send_instant(mqtt, rid, kind, params), events.record)
    yield c, mqtt, online, events
    events.stop()


def test_inject_and_clear_via_api(faults_api):
    c, mqtt, online, events = faults_api
    r = c.post(URL.format("AMR-404"), json={"fault": "STALL"})
    assert r.status_code == 404 and r.json()["code"] == "ERR-3003"
    online()
    app.state.fleet.apply_connection("AMR-001", ConnectionState.OFFLINE)
    r = c.post(URL.format("AMR-001"), json={"fault": "STALL"})
    assert r.status_code == 409 and r.json()["code"] == "ERR-4004"
    online()
    assert c.post(URL.format("AMR-001"), json={"fault": "JUMP"}).status_code == 422
    r = c.post(URL.format("AMR-001"), json={"fault": "SPEED_DEGRADE", "factor": 2})
    assert r.status_code == 422 and r.json()["code"] == "ERR-2001"

    r = c.post(URL.format("AMR-001"), json={"fault": "SPEED_DEGRADE", "factor": 0.6, "ramp_sec": 60,
                                            "duration_sec": 120})
    assert r.status_code == 202
    body = r.json()
    assert body["robot_id"] == "AMR-001" and body["fault_id"] == "F-0001" and body["fault"] == "SPEED_DEGRADE"
    sent = mqtt.instants[-1]
    assert sent.action_type == InstantActionType.INJECT_FAULT and sent.action_id == body["action_id"]
    assert sent.params == {"fault": "SPEED_DEGRADE", "factor": 0.6, "ramp_sec": 60.0, "duration_sec": 120.0}

    active = c.get("/api/v1/robots/faults").json()["faults"]
    assert [(f["fault_id"], f["robot_id"], f["fault"]) for f in active] == [("F-0001", "AMR-001", "SPEED_DEGRADE")]
    assert 0 < active[0]["remaining_sec"] <= 120

    r = c.post(URL.format("AMR-001"), json={"fault": "CLEAR"})
    assert r.status_code == 202 and r.json()["cleared"] == ["F-0001"]
    assert mqtt.instants[-1].action_type == InstantActionType.CLEAR_FAULT
    assert c.get("/api/v1/robots/faults").json()["faults"] == []

    events.flush()
    rows = sorted(events.query(kind="fault.", robot="AMR-001"), key=lambda e: e["id"])
    assert [e["kind"] for e in rows] == ["fault.injected", "fault.cleared"]
    assert rows[0]["data"]["fault_id"] == rows[1]["data"]["fault_id"] == "F-0001"
    assert rows[0]["site_id"] == "hq" and rows[1]["data"]["reason"] == "CLEARED"


def test_lifespan_registers_fault_tick():
    from fastapi.testclient import TestClient
    with TestClient(app):
        assert isinstance(app.state.faults, FaultManager)
        assert ("faults", app.state.faults.tick) in app.state.allocator.ticks
