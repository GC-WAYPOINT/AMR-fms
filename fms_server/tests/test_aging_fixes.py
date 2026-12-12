"""2026-12-12 cleanroom2 10시간 에이징에서 찾은 결함 회귀 시험.

- A-2: 오류(ERROR)로 멈춘 로봇의 작업이 끝나면, 차체가 벗어난 존·대기 자리 예약을 놓는다.
- A-3: 작업을 쥔 채 배터리 위험으로 오래 서 있는 로봇은 작업을 반납하고 충전하러 간다.
- A-4: 배정 한 주기에서 staging 목록을 pending 작업마다 다시 만들지 않는다 (작업 이력 정렬 반복).
"""
from common.schemas import BusySubState, ErrorInfo, ErrorLevel, RobotState
from fms_server.task import JobStatus
from fms_server.tests.test_traffic import dispatch, env, latest  # noqa: F401
from fms_server.tests.test_traffic_queue import WAIT, kinds, queue_zone


def _fatal():
    return [ErrorInfo(error_type='COLLISION', level=ErrorLevel.FATAL, description='wall')]


def test_faulted_robot_outside_wait_spot_releases_queue_head(env):
    queue_zone(env)
    a, order_a = dispatch(env, 'R1', 'east')
    assert kinds(env, 'R1') == [('wait', WAIT)]
    b, _ = dispatch(env, 'R3', 'east')
    assert b.traffic['waiting'] == '대기열 2번째 자리 대기'
    # A 가 대기 node(5,3)로 가다가 (2,2)에서 COLLISION 으로 멈췄다: 작업은 장애로 끝나고 로봇은 ERROR 로 서 있다.
    env['report']('R1', 2, 2, order_a, state=RobotState.ERROR, sub_state=None, errors=_fatal())
    assert env['jobs'].get(a.job_id).status == JobStatus.FAILED
    env['report']('R1', 2, 2, order_a, state=RobotState.ERROR, sub_state=None, errors=_fatal())
    env['coord'].tick_traffic()
    assert kinds(env, 'R1') == []                        # 차체가 벗어난 대기 자리는 놓는다
    env['coord'].tick_traffic()
    assert ('wait', WAIT) in kinds(env, 'R3')            # 뒤 로봇이 맨 앞(대기 node)을 잡는다


def test_faulted_robot_standing_on_wait_spot_keeps_it(env):
    queue_zone(env)
    a, order_a = dispatch(env, 'R1', 'east')
    p = order_a.nodes[WAIT].position
    env['report']('R1', p.x, p.y, order_a, state=RobotState.ERROR, sub_state=None, errors=_fatal())
    env['report']('R1', p.x, p.y, order_a, state=RobotState.ERROR, sub_state=None, errors=_fatal())
    env['coord'].tick_traffic()
    assert kinds(env, 'R1') == [('wait', WAIT)]          # 그 자리에 서 있으면 계속 쥔다


def _charging_env(env, monkeypatch, critical=15):
    from fms_server import battery as battery_mod
    from fms_server.battery import BatteryManager
    monkeypatch.setattr(battery_mod, 'CRITICAL_BAIL_AFTER', 0.0)
    clock = [1000.0]
    mgr = BatteryManager(env['coord'], env['registry'], env['fleet'], env['jobs'], env['tmp'],
                         clock=lambda: clock[0])
    mgr.set_policy('hq', {'enabled': True, 'low': 30, 'critical': critical, 'release': 60})
    return mgr, clock


def test_low_battery_robot_waiting_with_job_bails_out(env, monkeypatch):
    mgr, clock = _charging_env(env, monkeypatch)
    queue_zone(env)
    a, order_a = dispatch(env, 'R1', 'east')
    state = env['fleet'].get('R1').state
    env['fleet'].apply_state(state.model_copy(update=dict(
        battery=state.battery.model_copy(update=dict(charge=12.0)), sub_state=BusySubState.WAITING,
        state=RobotState.BUSY, order_id=order_a.order_id, order_update_id=order_a.order_update_id,
        timestamp=state.timestamp + 1)))
    mgr.tick()                                           # 처음 본 시각을 적는다
    clock[0] += 1
    mgr.tick()
    job = env['jobs'].get(a.job_id)
    assert job.status == JobStatus.FAILED and '배터리 위험' in (job.error or '')
    clones = [j for j in env['jobs'].list('hq') if j.retry_of == a.job_id]
    assert len(clones) == 1 and clones[0].status == JobStatus.PENDING


def test_low_battery_moving_robot_keeps_job(env, monkeypatch):
    mgr, clock = _charging_env(env, monkeypatch)
    queue_zone(env)
    a, order_a = dispatch(env, 'R1', 'east')
    state = env['fleet'].get('R1').state
    env['fleet'].apply_state(state.model_copy(update=dict(
        battery=state.battery.model_copy(update=dict(charge=12.0)), sub_state=BusySubState.MOVING,
        state=RobotState.BUSY, velocity=0.4, order_id=order_a.order_id, timestamp=state.timestamp + 1)))
    mgr.tick(); clock[0] += 1; mgr.tick()
    assert env['jobs'].get(a.job_id).status in (JobStatus.ASSIGNED, JobStatus.WORKING)


def test_preempt_staging_scans_jobs_once_per_cycle(env, monkeypatch):
    coord = env['coord']
    calls = []
    original = coord._store.list
    monkeypatch.setattr(coord._store, 'list', lambda *a, **k: calls.append(a) or original(*a, **k))
    for _ in range(20):
        env['jobs'].create('hq', [{'type': 'move', 'target': 'east'}], auto_assign=True)
    for rid in ('R1', 'R2', 'R3'):
        coord._quarantine[rid] = {'order_id': 'x', 'job_id': 'x', 'last_cancel': 1e18}   # 가용 로봇 없음
    coord.allocate_pending()
    assert len(calls) < 10                                # 예전: pending 작업마다 전체 정렬 (25번)
