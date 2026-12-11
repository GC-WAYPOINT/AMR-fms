"""장애 감지·재배정 (FR-S-10, 설계서 UC-S05 · 12/5 팀장 결정: 조건부 자동 재배정).

복제: 연결 끊김(OFFLINE·LWT)·오류(ERROR·FATAL). 복제 안 함: STALE·다른 오더 전환(불명확)·운영자 취소.
돌아온 로봇은 옛 오더 CANCEL, orderId 가 비기 전까지 배정 제외. 적재 후 장애는 복귀 시 DROP_ONLY.
"""
import time

from common.schemas import ConnectionState, ErrorInfo, ErrorLevel, InstantActionType, RobotState
from fms_server.main import app
from fms_server.task import JobStatus
from fms_server.tests.factories import make_state
from fms_server.tests.test_presets_allocator import BASE, env  # noqa: F401  (fixture)

MOVE = [{'type': 'move', 'target': 'a3'}]


def start(env, commands=MOVE):
    """AMR-001(가까움)·AMR-002 온라인, 작업 하나를 AMR-001 에 배정."""
    client, _, jobs, coord, _, online = env
    online('AMR-001', x=3.0, y=3.0)
    online('AMR-002', x=8.0, y=8.0)
    r = client.post(BASE + '/jobs', json={'commands': commands, 'auto_assign': True})
    job = jobs.get(r.json()['job_id'])
    coord.allocate_pending()
    assert job.status == JobStatus.ASSIGNED and job.robot_id == 'AMR-001'
    return job


def report(env, robot, **kw):
    _, registry, _, _, _, online = env
    store = registry.map_store('hq')
    m = store.list_maps()[0]
    app.state.fleet.apply_state(make_state(robot, map_id=store.map_uid(m.map_id),
                                           map_version=store.active_version(m.map_id), x=3.0, y=3.0, **kw))


def clones(jobs, job):
    return [j for j in jobs.list('hq') if j.retry_of == job.job_id]


def cancels(mqtt, robot):
    return [a for a in mqtt.instants if a.robot_id == robot and a.action_type == InstantActionType.CANCEL_ORDER]


def test_connection_lost_clones_and_reassigns_within_5s(env):
    _, _, jobs, coord, _, _ = env
    job = start(env)
    t0 = time.time()
    app.state.fleet.apply_connection('AMR-001', ConnectionState.CONNECTION_BROKEN)
    assert job.status == JobStatus.FAILED and '연결 끊김' in job.error
    [clone] = clones(jobs, job)
    assert clone.status == JobStatus.PENDING and clone.auto_assign and clone.robot_id is None
    coord.allocate_pending()   # 배정 루프 1초 tick 한 번
    assert clone.status == JobStatus.ASSIGNED and clone.robot_id == 'AMR-002'
    assert time.time() - t0 < 5.0
    assert 'AMR-001' in coord.quarantined()


def test_returning_robot_old_order_canceled_and_excluded(env):
    client, _, jobs, coord, mqtt, _ = env
    job = start(env)
    old_order = job.order_id
    app.state.fleet.apply_connection('AMR-001', ConnectionState.CONNECTION_BROKEN)
    coord.allocate_pending()   # 복제는 AMR-002 로
    # AMR-001 이 돌아와 옛 오더를 이어 가려 한다
    app.state.fleet.apply_connection('AMR-001', ConnectionState.ONLINE)
    report(env, 'AMR-001', order_id=old_order, state=RobotState.BUSY, header_id=5)
    assert len(cancels(mqtt, 'AMR-001')) == 1
    # 취소 확인 전에는 새 작업을 받지 않는다 (AMR-002 는 바쁘다)
    r = client.post(BASE + '/jobs', json={'commands': MOVE, 'auto_assign': True})
    waiting = jobs.get(r.json()['job_id'])
    coord.allocate_pending()
    assert waiting.status == JobStatus.PENDING and waiting.robot_id is None   # AMR-001 에 배정되지 않았다
    assert client.post(f"{BASE}/jobs/{waiting.job_id}/dispatch", json={'robot_id': 'AMR-001'}).status_code in (409, 422)
    # 로봇이 오더를 비웠다 → 배정 대상 복귀
    report(env, 'AMR-001', order_id=None, header_id=6)
    assert 'AMR-001' not in coord.quarantined()
    coord.allocate_pending()
    assert waiting.status == JobStatus.ASSIGNED and waiting.robot_id == 'AMR-001'


def test_stale_does_not_clone(env):
    _, _, jobs, coord, _, _ = env
    job = start(env)
    app.state.fleet.get('AMR-001')   # 보고만 끊긴다 (connection 은 ONLINE)
    with app.state.fleet._lock:
        app.state.fleet._robots['AMR-001'].last_state_at = time.time() - 60
        app.state.fleet._robots['AMR-001'].last_state_mono = time.monotonic() - 60
    coord.allocate_pending()
    coord.tick_safety()
    assert job.status == JobStatus.ASSIGNED and clones(jobs, job) == []
    assert coord.quarantined() == {}


def test_error_state_clones(env):
    _, _, jobs, coord, _, _ = env
    job = start(env)
    report(env, 'AMR-001', order_id=job.order_id, state=RobotState.BUSY, header_id=3)
    assert job.status == JobStatus.WORKING
    state = make_state('AMR-001', RobotState.BUSY, header_id=4, order_id=job.order_id, x=3.0, y=3.0)
    store = env[1].map_store('hq'); m = store.list_maps()[0]
    state = state.model_copy(update={'map_id': store.map_uid(m.map_id), 'map_version': store.active_version(m.map_id),
                                     'errors': [ErrorInfo(error_type='MOTOR', level=ErrorLevel.FATAL)]})
    app.state.fleet.apply_state(state)
    assert job.status == JobStatus.FAILED and 'MOTOR' in job.error
    assert len(clones(jobs, job)) == 1


def test_switched_order_and_operator_cancel_do_not_clone(env):
    client, _, jobs, coord, _, _ = env
    job = start(env)
    report(env, 'AMR-001', order_id=job.order_id, state=RobotState.BUSY, header_id=3)
    report(env, 'AMR-001', order_id='someone-else', state=RobotState.BUSY, header_id=4)
    assert job.status == JobStatus.FAILED and clones(jobs, job) == []   # 수신 불명확
    r = client.post(BASE + '/jobs', json={'commands': MOVE, 'auto_assign': True})
    other = jobs.get(r.json()['job_id'])
    coord.cancel(other.job_id)
    assert clones(jobs, other) == []


def test_loaded_fault_waits_and_drop_only_on_return(env):
    _, _, jobs, coord, mqtt, _ = env
    commands = [{'type': 'pickup', 'target': 'a1', 'duration': 5, 'params': {'payload_id': 'BOX-1'}},
                {'type': 'drop', 'target': 'a3', 'duration': 5, 'params': {'payload_id': 'BOX-1'}}]
    job = start(env, commands)
    job.done_commands = 1   # PICK 완료 — 로봇 위
    jobs.save(job)
    app.state.fleet.apply_connection('AMR-001', ConnectionState.OFFLINE)
    assert job.status == JobStatus.FAILED and clones(jobs, job) == []   # 다른 로봇은 그 박스를 들 수 없다
    app.state.fleet.apply_connection('AMR-001', ConnectionState.ONLINE)
    report(env, 'AMR-001', order_id=None, header_id=9)
    [drop] = clones(jobs, job)
    assert drop.robot_id == 'AMR-001' and [(c.kind, c.target) for c in drop.commands] == [('drop', 'a3')]
    assert drop.commands[0].params['payload_id'] == 'BOX-1'
    coord.allocate_pending()
    assert drop.status == JobStatus.ASSIGNED


def test_loaded_robot_in_error_drops_after_recovery(env):
    _, _, jobs, coord, _, _ = env
    commands = [{'type': 'pickup', 'target': 'a1', 'duration': 5, 'params': {'payload_id': 'BOX-1'}},
                {'type': 'drop', 'target': 'a3', 'duration': 5, 'params': {'payload_id': 'BOX-1'}}]
    job = start(env, commands)
    job.done_commands, job.acknowledged, job.status = 1, True, JobStatus.WORKING   # PICK 완료 보고까지 받았다
    jobs.save(job)
    report(env, 'AMR-001', order_id=None, state=RobotState.ERROR, header_id=4)   # 멈춰 섰다
    assert job.status == JobStatus.FAILED and clones(jobs, job) == []
    report(env, 'AMR-001', order_id=None, state=RobotState.ERROR, header_id=5)   # 오더는 비었지만 아직 오류
    assert clones(jobs, job) == []
    report(env, 'AMR-001', order_id=None, header_id=6)   # 운영자가 풀었다
    [drop] = clones(jobs, job)
    assert drop.robot_id == 'AMR-001' and drop.commands[0].target == 'a3'
