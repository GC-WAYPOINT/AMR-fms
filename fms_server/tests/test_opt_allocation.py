"""OPT 할당 전략 (FR-S-23, 설계서 FN-23 · 6.2-27). ortools 가 없으면 풀이 시험은 건너뛰고 COST 대체만 본다."""
import time

import pytest

from fms_server import allocator_opt
from fms_server.allocator_opt import OptJob, OptRobot, solve
from fms_server.main import app
from fms_server.task import JobStatus
from fms_server.tests.test_preassign import PLAN, busy, cfg, post  # noqa: F401  (fixture)
from fms_server.tests.test_presets_allocator import env  # noqa: F401  (fixture)

needs_ortools = pytest.mark.skipif(not allocator_opt.available(), reason="ortools 미설치 (선택 의존성)")
OPT = dict(PLAN, allocator='OPT', opt_limit_sec=1.0)


def _between(ids, seconds=3.0):
    return {(a, b): seconds for a in ids for b in ids if a != b}


@needs_ortools
def test_solve_assigns_nearest_and_orders():
    robots = [OptRobot('R1', 0.0), OptRobot('R2', 10.0)]
    jobs = [OptJob('J1', 5.0), OptJob('J2', 5.0), OptJob('J3', 5.0, due_s=30.0)]
    start = {('R1', 'J1'): 2, ('R1', 'J2'): 4, ('R1', 'J3'): 50,
             ('R2', 'J1'): 50, ('R2', 'J2'): 50, ('R2', 'J3'): 3}
    plan = solve(robots, jobs, {'start': start, 'between': _between(['J1', 'J2', 'J3'])})
    assert plan is not None and plan.optimal
    assert plan.sequences == {'R1': ['J1', 'J2'], 'R2': ['J3']}
    assert plan.completion == {'J1': 7.0, 'J2': 15.0, 'J3': 18.0}
    assert plan.first_jobs() == {'R1': 'J1', 'R2': 'J3'} and plan.robot_of('J2') == 'R1'


@needs_ortools
def test_solve_respects_allowed_robots_due_and_cap():
    robots = [OptRobot('R1', 0.0), OptRobot('R2', 0.0)]
    # J2 는 R2 만, 납기가 급한 J4 는 먼저. 로봇당 3건 상한 → 5건을 한 로봇에 몰지 않는다
    jobs = [OptJob(f'J{i}', 1.0, due_s=(5.0 if i == 4 else None), robots=({'R2'} if i == 2 else None))
            for i in range(5)]
    start = {(r, j.job_id): (1 if r == 'R1' else 30) for r in ('R1', 'R2') for j in jobs}
    plan = solve(robots, jobs, {'start': start, 'between': _between([j.job_id for j in jobs], 1.0)})
    assert plan.robot_of('J2') == 'R2'
    assert all(len(seq) <= allocator_opt.MAX_PER_ROBOT for seq in plan.sequences.values())
    assert len(plan.completion) == 5 and plan.late['J4'] == 0 and plan.completion['J4'] <= 5


def test_solve_without_ortools_returns_none(monkeypatch):
    monkeypatch.setattr(allocator_opt, 'cp_model', None)
    assert not allocator_opt.available()
    assert solve([OptRobot('R1')], [OptJob('J1')], {'start': {('R1', 'J1'): 1.0}}) is None


def test_solve_empty_inputs():
    assert solve([], [OptJob('J1')], {}) is None and solve([OptRobot('R1')], [], {}) is None


@needs_ortools
def test_opt_preassigns_and_records_objective(env, cfg):
    coord = env[3]
    busy(env)
    cfg['cfg'] = dict(OPT)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED and job.planned_robot == 'AMR-001'
    row = app.state.db.query("SELECT strategy, trigger_kind, terms FROM assignment_log WHERE job_id = ? AND chosen = 1"
                             " ORDER BY created_at DESC LIMIT 1", (job.job_id,))[0]
    assert (row['strategy'], row['trigger_kind']) == ('OPT', 'ASSIGN')
    assert '"opt": true' in row['terms'] and '"objective"' in row['terms']


@needs_ortools
def test_opt_period_and_urgent(env, cfg):
    coord = env[3]
    busy(env)
    cfg['cfg'] = dict(OPT, preassign=True)
    now = time.time()
    coord._replan_at['hq'] = now               # 방금 한 주기를 돌았다고 둔다
    job = post(env, 'a3')
    coord.allocate_pending(now=now + 1)        # 주기(5초) 전 — 그대로
    assert job.status == JobStatus.PENDING
    urgent = env[0].post('/api/v1/sites/hq/jobs', json={'commands': [{'type': 'move', 'target': 'a2'}],
                                                       'auto_assign': True, 'priority': 5}).json()
    coord.allocate_pending(now=now + 2)        # 우선순위 5 작업이 오면 주기 전이라도 바로
    assert env[2].get(urgent['job_id']).status == JobStatus.PLANNED   # 급한 작업이 로봇 하나를 먼저 받는다
    assert job.status == JobStatus.PENDING


@needs_ortools
def test_opt_moves_plan_to_free_robot(env, cfg):
    _, _, _, coord, _, online = env
    busy(env)
    cfg['cfg'] = dict(OPT)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED
    online('AMR-002', x=3.0, y=3.0)            # 목적지 옆에 빈 로봇
    coord.allocate_pending(now=time.time() + 10)
    assert job.status == JobStatus.ASSIGNED and job.robot_id == 'AMR-002' and job.reassign_count == 1
    kinds = app.state.db.query("SELECT strategy, trigger_kind FROM assignment_log WHERE job_id = ? AND robot_id = 'AMR-002'",
                               (job.job_id,))
    assert ('OPT', 'REASSIGN_OPT') in [tuple(r) for r in kinds]


def test_opt_falls_back_to_cost(env, cfg, monkeypatch):
    """해가 없으면(시간 초과·ortools 없음) 그 주기는 COST 사전 배정으로 계산한다."""
    coord = env[3]
    monkeypatch.setattr(allocator_opt, 'solve', lambda *a, **k: None)
    busy(env)
    cfg['cfg'] = dict(OPT)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED and job.planned_robot == 'AMR-001'
    row = app.state.db.query("SELECT strategy FROM assignment_log WHERE job_id = ? AND chosen = 1"
                             " ORDER BY created_at DESC LIMIT 1", (job.job_id,))[0]
    assert row['strategy'] == 'COST'


@needs_ortools
def test_opt_solves_outside_coordinator_lock(env, cfg, monkeypatch):
    """CP-SAT 풀이(최대 opt_limit_sec) 동안 코디네이터 락을 잡고 있지 않는다 — API·State 처리가 기다리지 않게."""
    coord = env[3]
    real, held = allocator_opt.solve, []

    def spy(*a, **k):
        held.append(coord.lock._is_owned())
        return real(*a, **k)

    monkeypatch.setattr(allocator_opt, 'solve', spy)
    busy(env)
    cfg['cfg'] = dict(OPT)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert held == [False]
    assert job.status == JobStatus.PLANNED and job.planned_robot == 'AMR-001'


def test_opt_without_ortools_uses_cost_same_tick(env, cfg, monkeypatch):
    """ortools 가 없으면 풀이 요청을 남기지 않고 같은 주기에 COST 로 계산한다."""
    coord = env[3]
    monkeypatch.setattr(allocator_opt, 'available', lambda: False)
    busy(env)
    cfg['cfg'] = dict(OPT)
    job = post(env, 'a3')
    coord.allocate_pending()
    assert job.status == JobStatus.PLANNED and coord._opt_requests == {}


def test_allocation_config_carries_opt_limit(tmp_path):
    from fms_server.appdb import AppDb
    from fms_server.strategy_config import StrategyConfig
    store = StrategyConfig(AppDb(tmp_path))
    assert store.allocation('hq')['opt_limit_sec'] == 1.0
