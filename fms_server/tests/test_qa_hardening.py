"""QA 시험성적서(2026-12-11) 결함 수정 회귀 시험.

D-01 배정 durable 저장, D-02 재시작 뒤 옛 오더 취소, D-03 늦은 OFFLINE 무시, D-06 손상 모델, D-07 맵 크기·해상도,
D-08 YAML 별칭, D-12 같은 ID 충돌, D-13 단조 시계, D-14 header_id 역순, D-16 MAP_SYNC_FAILED 알림,
D-17 배정 주기 저장 묶음, D-20 맵 있는 사이트 삭제, D-21 NFC 이름, D-22 멱등 키.
"""
import json
import time
import unicodedata

import pytest

from common.schemas import ConnectionState, ErrorInfo, ErrorLevel, InstantActionType, RobotState
from fms_server.experiments import ScenarioError, validate_yaml
from fms_server.fleet import Fleet, RobotLiveness
from fms_server.main import app
from fms_server.task import JobStatus, JobStore
from fms_server.tests.factories import make_state
from fms_server.tests.test_fault_reassign import cancels, clones, report, start
from fms_server.tests.test_missions_api import BASE as MBASE, api  # noqa: F401  (fixture)
from fms_server.tests.test_presets_allocator import BASE, env  # noqa: F401  (fixture)


# -- Fleet: 순서·시계·연결 ------------------------------------------------------

def test_out_of_order_header_is_dropped_but_restart_is_accepted():
    fleet = Fleet()
    assert fleet.apply_state(make_state("R", header_id=10, x=5.0))
    assert not fleet.apply_state(make_state("R", header_id=9, x=4.0))     # 늦게 온 옛 state
    assert fleet.get("R").state.pose.x == 5.0 and fleet.dropped_states == 1
    assert fleet.apply_state(make_state("R", header_id=10, x=5.1))        # 같은 번호는 받는다
    fleet.apply_connection("R", ConnectionState.ONLINE)                  # 재시작: header 가 1부터
    assert fleet.apply_state(make_state("R", header_id=1, x=0.5))
    assert fleet.get("R").state.pose.x == 0.5


def test_smaller_header_accepted_after_reorder_window(monkeypatch):
    mono = [100.0]
    monkeypatch.setattr("fms_server.fleet.time.monotonic", lambda: mono[0])
    fleet = Fleet()
    fleet.apply_state(make_state("R", header_id=50))
    mono[0] += 3.0                       # ONLINE 을 놓친 재시작: 창이 지나면 작은 값도 받는다
    assert fleet.apply_state(make_state("R", header_id=2))


def test_liveness_uses_monotonic_clock(monkeypatch):
    wall, mono = [1_900_000_000.0], [1000.0]
    monkeypatch.setattr("fms_server.fleet.time.time", lambda: wall[0])
    monkeypatch.setattr("fms_server.fleet.time.monotonic", lambda: mono[0])
    fleet = Fleet(stale_after=3.0)
    fleet.apply_state(make_state("R"))
    fleet.apply_connection("R", ConnectionState.ONLINE)
    wall[0] -= 60.0                       # 시계가 뒤로
    wall[0] += 5.0
    mono[0] += 5.0                        # 실제로 5초 지남
    assert fleet.get("R").liveness(3.0) == RobotLiveness.STALE


def test_stale_offline_is_ignored_but_lwt_is_not():
    fleet = Fleet()
    fleet.apply_state(make_state("R"))
    fleet.apply_connection("R", ConnectionState.ONLINE, time.time())
    assert not fleet.apply_connection("R", ConnectionState.OFFLINE, time.time() - 60)
    assert fleet.get("R").liveness(3.0) == RobotLiveness.ONLINE
    # LWT 는 접속 시각이 찍혀 있어도 받는다
    assert fleet.apply_connection("R", ConnectionState.CONNECTION_BROKEN, time.time() - 600)
    assert fleet.get("R").liveness(3.0) == RobotLiveness.LOST


def test_state_after_disconnect_revives_robot():
    fleet = Fleet()
    fleet.apply_state(make_state("R", header_id=1))
    fleet.apply_connection("R", ConnectionState.CONNECTION_BROKEN)
    assert fleet.get("R").liveness(3.0) == RobotLiveness.LOST
    fleet.apply_state(make_state("R", header_id=2))        # 끊김 소식 뒤에도 보고가 온다 = 살아 있다
    assert fleet.get("R").liveness(3.0) == RobotLiveness.ONLINE


def test_id_conflict_detected_from_connection_flapping():
    fleet = Fleet()
    fleet.apply_state(make_state("R"))
    for i in range(3):
        fleet.apply_connection("R", ConnectionState.ONLINE)
        fleet.apply_connection("R", ConnectionState.CONNECTION_BROKEN)
    fleet.apply_connection("R", ConnectionState.ONLINE)
    fleet.apply_state(make_state("R", header_id=2))
    record = fleet.get("R")
    assert record.id_conflict() and not record.available_for_job(3.0)


def test_id_conflict_detected_from_position_jumps():
    fleet = Fleet()
    fleet.apply_connection("R", ConnectionState.ONLINE)
    for i in range(6):
        fleet.apply_state(make_state("R", header_id=i + 1, x=1.0 if i % 2 else 30.0))
    assert fleet.get("R").id_conflict()


# -- 장애 재배정·재시작 ----------------------------------------------------------

def test_stale_offline_does_not_clone_job(env):
    _, _, jobs, coord, _, _ = env
    job = start(env)
    report(env, 'AMR-001', order_id=job.order_id, state=RobotState.BUSY, header_id=3)
    app.state.fleet.apply_connection('AMR-001', ConnectionState.OFFLINE, time.time() - 60)
    assert job.status in (JobStatus.ASSIGNED, JobStatus.WORKING) and clones(jobs, job) == []


def test_restart_cancels_order_of_failed_job(env):
    """재시작으로 배정 제외가 사라진 뒤 돌아온 로봇의 옛 오더도 취소한다 (D-02)."""
    _, _, jobs, coord, mqtt, _ = env
    job = start(env)
    old_order = job.order_id
    app.state.fleet.apply_connection('AMR-001', ConnectionState.CONNECTION_BROKEN)
    coord.allocate_pending()
    coord._quarantine.clear()                       # FMS 재시작으로 메모리 상태를 잃었다
    app.state.fleet.apply_connection('AMR-001', ConnectionState.ONLINE)
    report(env, 'AMR-001', order_id=old_order, state=RobotState.BUSY, header_id=5)
    assert len(cancels(mqtt, 'AMR-001')) == 1 and 'AMR-001' in coord.quarantined()
    report(env, 'AMR-001', order_id=None, header_id=6)
    assert 'AMR-001' not in coord.quarantined()


def test_own_active_order_is_not_canceled(env):
    _, _, _, coord, mqtt, _ = env
    job = start(env)
    report(env, 'AMR-001', order_id=job.order_id, state=RobotState.BUSY, header_id=3)
    assert cancels(mqtt, 'AMR-001') == [] and coord.quarantined() == {}


def test_dispatch_is_written_immediately_with_persist_delay(tmp_path, monkeypatch):
    monkeypatch.setenv("FMS_JOBS_PERSIST_DELAY", "30")
    store = JobStore(tmp_path)
    job = store.create("hq", [{"type": "move", "target": "a1"}], "R1")
    job.status = JobStatus.ASSIGNED
    store.save(job, durable=True)
    data = json.loads((tmp_path / "sites" / "hq" / "jobs.json").read_text())
    assert data["jobs"][job.job_id]["status"] == "assigned"


def test_batch_writes_once(tmp_path, monkeypatch):
    store = JobStore(tmp_path)
    writes = []
    real = store._write_site
    monkeypatch.setattr(store, "_write_site", lambda site: (writes.append(site), real(site)))
    with store.batch():
        for i in range(5):
            store.create("hq", [{"type": "move", "target": "a1"}], "R1")
        assert writes == []
    assert writes == ["hq"]


# -- 알림 -------------------------------------------------------------------------

def test_map_sync_failed_and_id_conflict_alerts(env):
    client, registry, _, _, _, online = env
    online('AMR-001', x=3.0, y=3.0)
    store = registry.map_store('hq')
    m = store.list_maps()[0]
    state = make_state('AMR-001', map_id=store.map_uid(m.map_id), map_version=store.active_version(m.map_id),
                       x=3.0, y=3.0, header_id=9)
    state = state.model_copy(update={"errors": [ErrorInfo(error_type="MAP_SYNC_FAILED", level=ErrorLevel.WARNING,
                                                          description="unzip 실패")]})
    app.state.fleet.apply_state(state)
    alerts = app.state.alerts
    alerts.tick()
    assert "map_sync_failed" in {a["rule"] for a in alerts.list(site='hq')}
    for _ in range(3):                                         # 같은 ID 두 대: 접속이 반복된다
        app.state.fleet.apply_connection('AMR-001', ConnectionState.CONNECTION_BROKEN)
        app.state.fleet.apply_connection('AMR-001', ConnectionState.ONLINE)
    alerts.tick()
    assert "robot_id_conflict" in {a["rule"] for a in alerts.list(site='hq')}


# -- 입력 검증 --------------------------------------------------------------------

def test_yaml_alias_is_rejected_quickly():
    lines = ['a0: &a0 ["lol","lol","lol","lol","lol","lol","lol","lol","lol"]']
    for i in range(1, 9):
        lines.append(f"a{i}: &a{i} [{','.join([f'*a{i - 1}'] * 9)}]")
    lines.append("name: bomb\nx: *a8")
    t = time.time()
    with pytest.raises(ScenarioError) as exc:
        validate_yaml("\n".join(lines))
    assert time.time() - t < 1.0 and "별칭" in str(exc.value.errors)


def test_external_id_with_different_body_conflicts(env):
    client = env[0]
    a = client.post(BASE + "/jobs", json={"commands": [{"type": "move", "target": "a1"}], "external_id": "WMS-1"})
    same = client.post(BASE + "/jobs", json={"commands": [{"type": "move", "target": "a1"}], "external_id": "WMS-1"})
    other = client.post(BASE + "/jobs", json={"commands": [{"type": "move", "target": "a2"}], "external_id": "WMS-1"})
    assert a.status_code == 200 and same.json()["job_id"] == a.json()["job_id"] and other.status_code == 409


def test_nfc_nfd_location_names_are_one_name(env):
    client = env[0]
    store = env[1].map_store('hq')
    map_id = store.list_maps()[0].map_id
    nfc = unicodedata.normalize("NFC", "하차A1")
    nfd = unicodedata.normalize("NFD", nfc)
    r1 = client.post(BASE + "/locations", json={"name": nfc, "map_id": map_id, "x": 1.0, "y": 1.0, "theta": 0})
    r2 = client.post(BASE + "/locations", json={"name": nfd, "map_id": map_id, "x": 2.0, "y": 1.0, "theta": 0})
    assert r1.status_code == 200 and r2.status_code in (409, 422)


def test_site_with_map_cannot_be_deleted_without_force(env):
    client = env[0]
    assert client.delete(BASE).status_code == 409
    assert client.delete(BASE + "?force=true").status_code == 200



def test_mission_idempotency_key(api):
    c, e = api
    e.place(("BOX-A", "BOLT", 5, "S1"))
    body = {"mission_type": "SUPPLY", "station": "ST-1", "item_code": "BOLT"}
    rs = [c.post(MBASE, json=body, headers={"Idempotency-Key": "k1"}) for _ in range(3)]
    assert len({r.json()["mission_id"] for r in rs}) == 1
    other = c.post(MBASE, json=dict(body, priority=1), headers={"Idempotency-Key": "k1"})
    assert other.status_code == 409
    assert e.db.query("SELECT COUNT(*) FROM mission")[0][0] == 1


# -- 끊김 확정 유예 (D-09 브로커 재시작) ------------------------------------------

def _lost_env(env, monkeypatch, grace=0.2):
    import fms_server.task as task_mod
    monkeypatch.setattr(task_mod, "LOST_CONFIRM_S", grace)
    return start(env)


def test_disconnect_is_confirmed_after_grace(env, monkeypatch):
    _, _, jobs, coord, _, _ = env
    job = _lost_env(env, monkeypatch)
    app.state.fleet.apply_connection('AMR-001', ConnectionState.CONNECTION_BROKEN)
    assert job.status == JobStatus.ASSIGNED                  # 아직 유예 중
    time.sleep(0.25)
    coord.tick_safety()
    assert job.status == JobStatus.FAILED and len(clones(jobs, job)) == 1


def test_disconnect_during_broker_outage_is_ignored(env, monkeypatch):
    _, _, jobs, coord, mqtt, _ = env
    job = _lost_env(env, monkeypatch)
    app.state.fleet.apply_connection('AMR-001', ConnectionState.CONNECTION_BROKEN)   # 브로커가 종료하며 내보낸 LWT
    mqtt.last_disconnect_mono = time.monotonic()                                      # 곧 FMS 도 끊긴다
    time.sleep(0.25)
    coord.tick_safety()
    assert job.status in (JobStatus.ASSIGNED, JobStatus.WORKING) and clones(jobs, job) == []


def test_state_after_disconnect_cancels_pending_fault(env, monkeypatch):
    _, _, jobs, coord, _, _ = env
    job = _lost_env(env, monkeypatch)
    app.state.fleet.apply_connection('AMR-001', ConnectionState.CONNECTION_BROKEN)
    report(env, 'AMR-001', order_id=job.order_id, state=RobotState.BUSY, header_id=7)
    time.sleep(0.25)
    coord.tick_safety()
    assert job.status in (JobStatus.ASSIGNED, JobStatus.WORKING) and clones(jobs, job) == []


# -- fleet 이벤트 전용 스레드 (2026-12-12 에이징: paho 스레드가 락을 기다려 keepalive 끊김) -----------

def test_fleet_event_queue_coalesces_states_and_keeps_order():
    import threading as _t
    from fms_server.fleet import FleetEvent, RobotRecord
    from fms_server.task import _FleetEventQueue
    gate, seen = _t.Event(), []

    def handler(ev):
        gate.wait(5)
        seen.append((ev.kind, ev.robot_id, ev.record.state.header_id if ev.record.state else None))

    q = _FleetEventQueue(handler)
    rec = lambda h: RobotRecord(robot_id="R", state=make_state("R", header_id=h))   # noqa: E731
    q.put(FleetEvent("state", "R", rec(1)))          # 처리 중 (gate 대기)
    time.sleep(0.05)
    for h in (2, 3, 4):
        q.put(FleetEvent("state", "R", rec(h)))      # 하나로 합쳐진다 -> 4
    q.put(FleetEvent("connection", "R", rec(4)))
    q.put(FleetEvent("state", "R", rec(5)))          # connection 뒤
    gate.set()
    assert q.drain(5)
    q.stop()
    assert seen == [("state", "R", 1), ("state", "R", 4), ("connection", "R", 4), ("state", "R", 5)]
    assert q.coalesced == 2


def test_coordinator_processes_reports_off_the_mqtt_thread(env, monkeypatch):
    import fms_server.task as task_mod
    _, _, jobs, coord, _, _ = env
    job = start(env)
    coord.stop()
    monkeypatch.setattr(task_mod, "FLEET_EVENT_THREAD", True)
    coord.start()
    try:
        with coord.lock:                                   # 배정 루프가 락을 쥐고 있어도
            t = time.time()
            report(env, 'AMR-001', order_id=job.order_id, state=RobotState.BUSY, header_id=9)
            assert time.time() - t < 0.5                   # 보고를 받는 쪽(paho 스레드)은 막히지 않는다
        assert coord.drain_fleet_events(5)
    finally:
        coord.stop()
        monkeypatch.setattr(task_mod, "FLEET_EVENT_THREAD", False)
        coord.start()
