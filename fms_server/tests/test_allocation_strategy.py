"""작업 자동 할당 전략 (FR-S-04): GREEDY 기본, COST 5항 비용, OPT→COST 대체, 스테이션 동시 접근 상한."""
import time

import pytest

from fms_server.appdb import AppDb
from fms_server.assign import cost_rank, resolve_strategy
from fms_server.strategy_config import StrategyConfig
from fms_server.task import JobStatus
from fms_server.tests.test_presets_allocator import BASE, env  # noqa: F401  (fixture)

MOVE = [{'type': 'move', 'target': 'a3'}]   # a3 = (3, 3)


@pytest.fixture
def strategy(env):
    coord = env[3]
    saved = coord.allocation_strategy
    holder = {}
    coord.allocation_strategy = lambda site: holder.get('cfg')
    yield holder
    coord.allocation_strategy = saved


def post(env, commands=MOVE, **kw):
    client, _, jobs, _, _, _ = env
    r = client.post(BASE + '/jobs', json={'commands': commands, 'auto_assign': True, **kw})
    assert r.status_code in (200, 201), r.text
    return jobs.get(r.json()['job_id'])


def two_robots(env):
    """AMR-001: 목적지 위, 배터리 60 / AMR-002: 멀리(8,8), 배터리 95."""
    online = env[5]
    online('AMR-001', x=3.0, y=3.0, battery=60.0)
    online('AMR-002', x=8.0, y=8.0, battery=95.0)


def test_greedy_default_unchanged(env, strategy):
    two_robots(env)
    job = post(env)
    env[3].allocate_pending()
    assert job.robot_id == 'AMR-001'   # 거리 0 + 배터리 0.2×40 = 8 < 7.07 + 1


def test_cost_weighs_battery(env, strategy):
    strategy['cfg'] = {'allocator': 'COST', 'weights': {}, 'default_max_inbound': 0}
    two_robots(env)
    job = post(env)
    env[3].allocate_pending()
    # COST(기본 가중치): AMR-001 = 0.8×40 = 32 / AMR-002 = 1.0×(7.07/0.5) + 0.8×5 ≈ 18.1
    assert job.status == JobStatus.ASSIGNED and job.robot_id == 'AMR-002'
    from fms_server.main import app
    rows = app.state.db.query("SELECT robot_id, strategy, terms FROM assignment_log WHERE job_id = ? AND chosen = 1",
                              (job.job_id,))
    assert rows[-1]['strategy'] == 'COST' and '"congestion"' in rows[-1]['terms']   # 배정 근거에 전략·5항 (FR-S-25)


def test_opt_falls_back_to_cost_and_unknown_to_greedy():
    assert resolve_strategy('OPT') == 'COST' and resolve_strategy('cost') == 'COST'
    assert resolve_strategy(None) == 'GREEDY' and resolve_strategy('FOO') == 'GREEDY'


def test_station_inbound_limit(env, strategy):
    _, registry, jobs, coord, _, online = env
    registry.location_store('hq').create('st', 'f1', 4, 4, 0, 'station')
    strategy['cfg'] = {'allocator': 'COST', 'weights': {}, 'default_max_inbound': 1}
    online('AMR-001', x=3.0, y=3.0)
    online('AMR-002', x=5.0, y=5.0)
    first = post(env, [{'type': 'move', 'target': 'st'}])
    second = post(env, [{'type': 'move', 'target': 'st'}])
    coord.allocate_pending()
    assert first.status == JobStatus.ASSIGNED
    assert second.status == JobStatus.PENDING and '동시 접근 상한 (1/1)' in second.error
    # 일반 지점(a3)은 상한과 무관
    other = post(env)
    online('AMR-003', x=2.0, y=2.0)
    coord.allocate_pending()
    assert other.status == JobStatus.ASSIGNED


class _Rec:
    def __init__(self, rid, charge):
        from types import SimpleNamespace
        self.robot_id = rid
        self.state = SimpleNamespace(battery=SimpleNamespace(charge=charge))


class _Job:
    resolved_steps = [{'map_id': 'f1', 'pose': {'x': 0.0, 'y': 0.0}}]

    def __init__(self, deadline=None):
        self.deadline = deadline


def test_cost_terms_due_wait_congestion():
    now = time.time()
    terms = {'A': {'travel': 10.0, 'floor': 0.0, 'wait': 0.0}, 'B': {'travel': 5.0, 'floor': 0.0, 'wait': 0.0}}
    deadline = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(now + 15))
    order = cost_rank(_Job(deadline), [_Rec('A', 100), _Rec('B', 100)], terms, now=now, inbound=1,
                      others=[('A', 'f1', 0.5, 0.5), ('C', 'f1', 1.0, 0.0), ('D', 'f1', 9.0, 9.0)])
    a, b = terms['A'], terms['B']
    assert a['travel'] == 20.0 and b['travel'] == 10.0          # 거리 / 0.5 m/s
    assert a['wait'] == b['wait'] == 30.0                       # 먼저 가는 작업 1건
    assert a['congestion'] == 10.0 and b['congestion'] == 20.0  # 반경 3 m 안 다른 로봇 (자기 자신 제외)
    assert a['due'] == pytest.approx(35.0, abs=1.5) and b['due'] == pytest.approx(25.0, abs=1.5)
    assert order[0] == 'B' and set(a) >= {'travel', 'wait', 'battery', 'congestion', 'due', 'total'}


def test_weights_change_order():
    terms = {'A': {'travel': 1.0, 'floor': 0.0}, 'B': {'travel': 10.0, 'floor': 0.0}}
    recs = [_Rec('A', 20), _Rec('B', 100)]
    assert cost_rank(_Job(), recs, dict(terms), now=0.0)[0] == 'B'   # 배터리 80%p × 0.8 > 이동 18 s
    assert cost_rank(_Job(), recs, dict(terms), now=0.0, weights={'w_battery': 0.0})[0] == 'A'


def test_strategy_config_allocation(tmp_path):
    db = AppDb(tmp_path)
    store = StrategyConfig(db)
    assert store.allocation('hq') == {'allocator': 'GREEDY', 'weights': {}, 'topk': 5,
                                      'default_max_inbound': 2, 'use_ai_congestion': False,
                                      'congestion_lambda': 0.8, 'configured': False, 'preassign': True,
                                      'reassign_threshold_pct': 10.0, 'reassign_max': 2, 'reassign_lock_sec': 2.0,
                                      'opt_period_sec': 5.0, 'opt_limit_sec': 1.0,
                                      'integrated_cost': True, 'dry_run_budget_ms': 300}   # FR-S-22
    store.update_dispatch('hq', {'default_max_inbound': 3})
    with db.transaction() as conn:
        conn.execute("UPDATE strategy_config SET allocator = 'COST', w_due = 2.0 WHERE site_id = 'hq' AND is_active = 1")
    store._cache.clear()
    got = store.allocation('hq')
    assert got['allocator'] == 'COST' and got['weights']['w_due'] == 2.0 and got['default_max_inbound'] == 3
    assert got['integrated_cost'] is True and got['dry_run_budget_ms'] == 300
    db.close()
