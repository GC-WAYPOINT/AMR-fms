"""사전 배정·재배치 (FR-S-21, 설계서 UC-S13 · 그림 6.32)."""
import time

import pytest
from common.schemas import ConnectionState, RobotState

from fms_server.main import app
from fms_server.task import Job, JobStatus
from fms_server.tests.test_presets_allocator import BASE, env  # noqa: F401  (fixture)

PLAN = {'allocator': 'COST', 'weights': {}, 'default_max_inbound': 0, 'preassign': True,
        'reassign_threshold_pct': 10.0, 'reassign_max': 2, 'reassign_lock_sec': 2.0, 'opt_period_sec': 5.0}


@pytest.fixture
def cfg(env):
    coord = env[3]
    saved = coord.allocation_strategy
    holder = {'cfg': dict(PLAN)}
    coord.allocation_strategy = lambda site: holder['cfg']
    coord._replan_at.clear()
    yield holder
    coord.allocation_strategy = saved
    coord._replan_at.clear()


def post(env, target):
    client, _, jobs, _, _, _ = env
    r = client.post(BASE + '/jobs', json={'commands': [{'type': 'move', 'target': target}], 'auto_assign': True})
    return jobs.get(r.json()['job_id'])


def busy(env, header=10):
    """AMR-001 을 (8,8) 에서 a1 로 가는 작업 중으로 만든다."""
    _, _, _, coord, _, online = env
    online('AMR-001', x=8.0, y=8.0)
    first = post(env, 'a1')
    coord.allocate_pending()
    assert first.robot_id == 'AMR-001'
    online('AMR-001', x=8.0, y=8.0, state=RobotState.BUSY, order_id=first.order_id, header_id=header)
    assert first.status == JobStatus.WORKING
    return first


def test_preassign_one_per_robot_and_dispatch_when_free(env, cfg):
    _, _, _, coord, mqtt, online = env
    first = busy(env)
    second, third = post(env, 'a3'), post(env, 'a2')
    sent = len(mqtt.orders)
    coord.allocate_pending()
    assert second.status == JobStatus.PLANNED and second.planned_robot == 'AMR-001' and second.robot_id is None
    assert third.status == JobStatus.PENDING                 # 로봇당 1건
    assert len(mqtt.orders) == sent                          # 오더는 아직 없다
    online('AMR-001', x=1.0, y=1.0, order_id=None, header_id=20)   # 앞 작업 끝
    assert first.status == JobStatus.SUCCESS
    coord.allocate_pending()
    assert second.status == JobStatus.ASSIGNED and second.robot_id == 'AMR-001' and second.planned_robot is None
    assert third.status == JobStatus.PLANNED and third.planned_robot == 'AMR-001'   # 다음 사전 배정
    rows = app.state.db.query("SELECT strategy, trigger_kind FROM assignment_log WHERE job_id = ? AND chosen = 1",
                              (second.job_id,))
    assert tuple(rows[-1]) == ('COST', 'ASSIGN')


def test_greedy_or_preassign_off_does_nothing(env, cfg):
    coord = env[3]
    busy(env)
    cfg['cfg'] = dict(PLAN, preassign=False)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert job.status == JobStatus.PENDING
    cfg['cfg'] = dict(PLAN, allocator='GREEDY')
    coord.allocate_pending()
    assert job.status == JobStatus.PENDING


def test_replan_to_free_robot_when_10pct_cheaper(env, cfg):
    _, _, _, coord, _, online = env
    busy(env)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED
    online('AMR-002', x=3.0, y=3.0)          # 목적지 옆에 빈 로봇이 생겼다
    coord.allocate_pending(now=time.time() + 1)   # 주기(5초) 전에는 바꾸지 않는다
    assert job.status == JobStatus.PLANNED
    coord.allocate_pending(now=time.time() + 10)
    assert job.status == JobStatus.ASSIGNED and job.robot_id == 'AMR-002' and job.reassign_count == 1
    kinds = [r[0] for r in app.state.db.query(
        "SELECT trigger_kind FROM assignment_log WHERE job_id = ? AND robot_id = 'AMR-002' ORDER BY created_at",
        (job.job_id,))]
    assert 'REASSIGN_OPT' in kinds   # 재배치 근거 (계기·비용 차이)


def test_replan_limit_and_lock(env, cfg):
    _, _, _, coord, _, online = env
    first = busy(env)
    job = post(env, 'a3')
    coord.allocate_pending()
    online('AMR-002', x=3.0, y=3.0)
    cfg['cfg'] = dict(PLAN, reassign_max=0)
    coord.allocate_pending(now=time.time() + 10)
    assert job.status == JobStatus.PLANNED and job.planned_robot == 'AMR-001'   # 횟수 초과
    cfg['cfg'] = dict(PLAN)
    coord._replan_at.clear()
    online('AMR-001', x=1.2, y=1.2, state=RobotState.BUSY, order_id=first.order_id, header_id=30)   # 거의 도착
    coord.allocate_pending(now=time.time() + 20)
    assert job.status == JobStatus.PLANNED and job.planned_robot == 'AMR-001'   # 오더 직전 잠금


def test_planned_robot_lost_releases(env, cfg):
    coord = env[3]
    busy(env)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED
    app.state.fleet.apply_connection('AMR-001', ConnectionState.CONNECTION_BROKEN)
    coord.allocate_pending()
    assert job.planned_robot is None and job.status in (JobStatus.PENDING, JobStatus.PLANNED)
    assert job.reassign_count == 0


def test_cancel_planned(env, cfg):
    coord = env[3]
    busy(env)
    job = post(env, 'a3')
    coord.allocate_pending()
    coord.cancel(job.job_id)
    assert job.status == JobStatus.CANCELED and job.planned_robot is None


def test_job_roundtrip_keeps_plan_fields():
    job = Job.from_dict('hq-J1', {'site_id': 'hq', 'status': 'planned', 'planned_robot': 'AMR-001',
                                  'planned_cost': 12.5, 'reassign_count': 1})
    again = Job.from_dict('hq-J1', job.to_dict())
    assert again.status == JobStatus.PLANNED and again.planned_robot == 'AMR-001'
    assert again.planned_cost == 12.5 and again.reassign_count == 1


def _free_planned(env, cfg):
    """AMR-001 에 a3 작업을 사전 배정한 뒤 앞 작업을 끝낸다 (다음 tick 에 오더가 나갈 상태)."""
    _, _, _, coord, _, online = env
    busy(env)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED and job.planned_robot == 'AMR-001'
    online('AMR-001', x=1.0, y=1.0, order_id=None, header_id=20)
    return job


@pytest.mark.parametrize('ops', [
    {'paused': True},                                            # 현장 전체 정지
    {'paused': True, 'map_ids': ['f1']},                         # 맵 범위 정지
    {'evacuation': {'active': True, 'mode': 'pause'}},           # 대피
])
def test_planned_waits_while_site_stopped(env, cfg, ops):
    _, registry, _, coord, mqtt, _ = env
    job = _free_planned(env, cfg)

    def stop(o):
        for key, value in ops.items():
            if isinstance(value, dict):
                o[key].update(value)
            else:
                o[key] = value
    registry.update_ops('hq', stop)
    sent = len(mqtt.orders)
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED and job.planned_robot == 'AMR-001'   # 사전 배정은 유지
    assert len(mqtt.orders) == sent and job.error                               # 오더 없음, 이유 기록
    registry.update_ops('hq', lambda o: (o.update(paused=False, map_ids=[]), o['evacuation'].update(active=False)))
    coord.allocate_pending()
    assert job.status == JobStatus.ASSIGNED and job.robot_id == 'AMR-001'


def test_planned_respects_inbound_cap(env, cfg):
    """FR-S-24 동시 접근 상한은 사전 배정 작업이 오더를 받을 때도 적용된다."""
    _, registry, jobs, coord, mqtt, online = env
    job = _free_planned(env, cfg)
    registry.location_store('hq').update('a3', max_inbound=1)
    online('AMR-002', x=8.0, y=1.0)
    other = jobs.get(env[0].post(BASE + '/jobs', json={'commands': [{'type': 'move', 'target': 'a3'}],
                                                       'robot_id': 'AMR-002'}).json()['job_id'])
    coord.dispatch(other.job_id, 'AMR-002')             # a3 로 가는 작업이 이미 1건
    sent = len(mqtt.orders)
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED and len(mqtt.orders) == sent
    assert '동시 접근 상한' in job.error
    coord.cancel(other.job_id)
    online('AMR-002', x=8.0, y=1.0, order_id=None, header_id=40)   # 취소 확인
    coord.allocate_pending()
    assert job.status == JobStatus.ASSIGNED and job.robot_id == 'AMR-001'


def test_planned_counts_as_open_for_station_delete():
    from fms_server.pickup_stations import OPEN_JOB_STATUSES
    assert 'planned' in OPEN_JOB_STATUSES and 'blocked' in OPEN_JOB_STATUSES
