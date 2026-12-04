"""FR-U-13 로봇 비상정지·해제 — API-065 (POST /robots/{id}/actions), 무응답 알림(MSG-032), 작업 유지."""
from __future__ import annotations

import time

import pytest

from common.schemas import ConnectionState, InstantActionType, RobotState
from fms_server.alerts import ESTOP_CONFIRM_SEC, AlertManager
from fms_server.events import EventLog
from fms_server.main import app
from fms_server.task import JobStatus
from fms_server.tests.test_presets_allocator import BASE, env, preset  # noqa: F401  (fixture)

URL = "/api/v1/robots/{}/actions"


@pytest.fixture
def alerts(env, tmp_path):
    """로봇 명령 API 를 가짜 MQTT 로 돌리고, 시계를 조작할 수 있는 알림 관리자를 붙인다."""
    c, registry, jobs, coord, mqtt, online = env
    app.state.mqtt = mqtt
    now = [time.time()]
    events = EventLog(tmp_path / "estop-events")
    app.state.events = coord._events = events
    manager = AlertManager(events, coord, battery=app.state.battery, clock=lambda: now[0])
    app.state.alerts = manager
    yield manager, now
    events.stop()


def act(c, robot, action, **body):
    return c.post(URL.format(robot), json={"action": action, **body})


def open_keys(manager):
    app.state.events.flush()
    return sorted(a["key"].split(":")[0] for a in manager.list(site="hq"))


def test_estop_and_release_via_actions(env, alerts):
    c, _, _, _, mqtt, online = env
    r = act(c, "AMR-404", "EMERGENCY_STOP")
    assert r.status_code == 404 and r.json()["code"] == "ERR-3003"
    assert act(c, "AMR-001", "JUMP").status_code == 422
    online()
    app.state.fleet.apply_connection("AMR-001", ConnectionState.OFFLINE)
    r = act(c, "AMR-001", "EMERGENCY_STOP")
    assert r.status_code == 409 and r.json()["code"] == "ERR-4004"
    online()
    r = act(c, "AMR-001", "RELEASE_ESTOP")
    assert r.status_code == 409 and r.json()["code"] == "ERR-4007"           # 비상정지가 아니다

    r = act(c, "AMR-001", "EMERGENCY_STOP", reason="작업자 진입")
    assert r.status_code == 202
    body = r.json()
    assert body["robot_id"] == "AMR-001" and body["action"] == "EMERGENCY_STOP"
    assert body["action_id"].startswith("ESTOP-") and body["accepted_at"].endswith("Z")
    sent = mqtt.instants[-1]
    assert sent.action_type == InstantActionType.EMERGENCY_STOP and sent.params == {"reason": "작업자 진입"}
    assert sent.action_id == body["action_id"]

    online(state=RobotState.EMERGENCY)
    r = act(c, "AMR-001", "EMERGENCY_STOP")
    assert r.status_code == 409 and r.json()["code"] == "ERR-4007"           # 이미 비상정지
    r = act(c, "AMR-001", "RELEASE_ESTOP")
    assert r.status_code == 202 and mqtt.instants[-1].action_type == InstantActionType.RELEASE_ESTOP
    assert mqtt.instants[-1].params == {}
    app.state.events.flush()
    commands = app.state.events.query(kind="robot.command", robot="AMR-001")
    commands = sorted(commands, key=lambda e: e["id"])                       # query 는 최신순
    assert [e["data"]["command"] for e in commands] == ["EMERGENCY_STOP", "RELEASE_ESTOP"]
    assert commands[0]["data"]["reason"] == "작업자 진입"


def test_pause_resume_rules_via_actions(env, alerts):
    c, _, _, _, mqtt, online = env
    online()
    assert act(c, "AMR-001", "RESUME").json()["code"] == "ERR-4007"
    assert act(c, "AMR-001", "PAUSE").status_code == 202
    assert act(c, "AMR-001", "RESET_ERROR").status_code == 202
    assert [a.action_type for a in mqtt.instants] == [InstantActionType.PAUSE, InstantActionType.RESET_ERROR]


def test_estop_without_emergency_report_opens_alert(env, alerts):
    c, _, _, _, _, online = env
    manager, now = alerts
    online()
    assert act(c, "AMR-001", "EMERGENCY_STOP").status_code == 202
    manager.tick()
    assert "estop_timeout" not in open_keys(manager)                         # 아직 2초 안
    now[0] += ESTOP_CONFIRM_SEC + 0.1
    manager.tick()
    assert "estop_timeout" in open_keys(manager)
    alert = next(a for a in manager.list(site="hq") if a["rule"] == "estop_timeout")
    assert "응답하지 않습니다" in alert["message"] and alert["data"]["robot_id"] == "AMR-001"
    # 늦게라도 EMERGENCY 를 보고하면 무응답 알림은 닫히고 비상정지 상태 알림이 대신 열린다
    online(state=RobotState.EMERGENCY)
    manager.tick()
    assert open_keys(manager) == ["robot_error"]


def test_estop_confirmed_in_time_and_ack_closes(env, alerts):
    c, _, _, _, _, online = env
    manager, now = alerts
    online()
    act(c, "AMR-001", "EMERGENCY_STOP")
    online(state=RobotState.EMERGENCY)
    now[0] += ESTOP_CONFIRM_SEC + 1
    manager.tick()
    assert "estop_timeout" not in open_keys(manager)
    # 무응답 알림은 운영자 확인(ack)으로 닫힌다
    online()
    act(c, "AMR-001", "EMERGENCY_STOP")
    now[0] += ESTOP_CONFIRM_SEC + 1
    manager.tick()
    alert = next(a for a in manager.list(site="hq") if a["rule"] == "estop_timeout")
    assert not c.post(f"/api/v1/alerts/{alert['id']}/ack").json()["open"]
    manager.tick()
    assert "estop_timeout" not in open_keys(manager)


def test_estop_keeps_job_and_release_continues(env, alerts):
    """비상정지는 오더·작업을 지우지 않는다. 해제 뒤 같은 오더로 이어서 보고하면 작업이 계속된다."""
    c, _, jobs, coord, mqtt, online = env
    p = preset(c, [{"type": "move", "target": "a1"}])
    online()
    job_id = c.post(BASE + f"/presets/{p['preset_id']}/publish", json={}).json()["job_id"]
    coord.allocate_pending()
    job = jobs.get(job_id)
    assert job.status == JobStatus.ASSIGNED and mqtt.orders
    order_id = mqtt.orders[-1].order_id
    online(state=RobotState.BUSY, order_id=order_id)
    before = jobs.get(job_id).status
    assert before in (JobStatus.ASSIGNED, JobStatus.WORKING)
    leases = dict(coord.traffic.data["leases"])

    assert act(c, "AMR-001", "EMERGENCY_STOP").status_code == 202
    online(state=RobotState.EMERGENCY, order_id=order_id)
    coord.allocate_pending()
    job = jobs.get(job_id)
    assert job.status == before and job.robot_id == "AMR-001"                # 작업 유지
    assert coord.traffic.data["leases"] == leases                            # 예약 유지
    assert not any(a.action_type == InstantActionType.CANCEL_ORDER for a in mqtt.instants)

    assert act(c, "AMR-001", "RELEASE_ESTOP").status_code == 202
    online(state=RobotState.BUSY, order_id=order_id)
    coord.allocate_pending()
    assert jobs.get(job_id).status in (JobStatus.ASSIGNED, JobStatus.WORKING)
