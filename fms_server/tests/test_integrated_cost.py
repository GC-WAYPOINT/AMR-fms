"""통합 비용 (FR-S-22, 설계서 FN-22): 1차 비용 상위 k 후보만 대기 포함 도착 시각으로 다시 줄 세운다."""
import time
from types import SimpleNamespace

from fms_server.task import resolve_steps
from fms_server.tests.test_reservation_strategy import enable
from fms_server.tests.test_traffic import env  # noqa: F401  (fixture)


def _site(e):
    return e['registry'].get_site('hq')


def _job(e, target='east'):
    return e['jobs'].create('hq', [{'type': 'move', 'target': target}], None)


def test_dry_prepare_does_not_reserve(env):
    e = env
    enable(e)
    e['report']('R1', 3, 3)
    job = _job(e)
    coord = e['coord']
    record = coord._fleet.get('R1')
    assignment = _site(e).robots['R1']
    before = len(coord.traffic.reservations.table.plans())
    estimate = coord._dry_arrival(job, record, assignment, resolve_steps(job.commands, 'hq', e['registry']))
    assert estimate and estimate['arrival_s'] >= estimate['travel_s'] > 0 and estimate['wait_s'] == 0
    assert len(coord.traffic.reservations.table.plans()) == before


def test_rank_reorders_tested_candidates_and_respects_budget(env, monkeypatch):
    e = env
    enable(e)
    coord, site = e['coord'], _site(e)
    job = _job(e)
    records = [SimpleNamespace(robot_id=r) for r in ('R1', 'R2', 'R3')]
    arrivals = {'R1': 30.0, 'R2': 5.0, 'R3': 1.0}
    calls = []

    def fake(job_, record, assignment, resolved):
        calls.append(record.robot_id)
        return {'wait_s': arrivals[record.robot_id] - 1, 'travel_s': 1.0, 'arrival_s': arrivals[record.robot_id]}

    monkeypatch.setattr(coord, '_dry_arrival', fake)
    terms = {}
    alloc = {'topk': 2, 'dry_run_budget_ms': 300}
    order = coord._integrated_rank(job, ['R1', 'R2', 'R3'], records, site, alloc, terms, {})
    assert order == ['R2', 'R1', 'R3']                 # 상위 2대만 시험, R3 는 1차 비용 순서 그대로 뒤
    assert calls == ['R1', 'R2'] and terms['R2']['arrival_s'] == 5.0
    calls.clear()
    spent = {'hq': time.monotonic() - 1}               # 이번 주기 시간 상한을 이미 넘었다
    assert coord._integrated_rank(job, ['R1', 'R2', 'R3'], records, site, alloc, {}, spent) == ['R1', 'R2', 'R3']
    assert calls == []


def test_zone_map_keeps_primary_order(env, monkeypatch):
    e = env
    coord = e['coord']
    job = _job(e)
    monkeypatch.setattr(coord, '_dry_arrival', lambda *a: (_ for _ in ()).throw(AssertionError('호출되면 안 된다')))
    records = [SimpleNamespace(robot_id=r) for r in ('R1', 'R2')]
    assert coord._integrated_rank(job, ['R1', 'R2'], records, _site(e), {'topk': 5}, {}, {}) == ['R1', 'R2']


def test_allocation_with_integrated_cost_dispatches_and_leaves_no_probe(env):
    e = env
    enable(e)
    coord = e['coord']
    coord.allocation_strategy = lambda site: {'allocator': 'COST', 'topk': 5, 'integrated_cost': True,
                                              'dry_run_budget_ms': 300, 'default_max_inbound': 0}
    e['report']('R1', 3, 3)
    e['report']('R2', 3, 7)
    job = e['jobs'].create('hq', [{'type': 'move', 'target': 'east'}], None, auto_assign=True)
    coord.allocate_pending()
    plans = coord.traffic.reservations.table.plans()
    assert job.robot_id in ('R1', 'R2')
    assert all(not p.order_id.endswith('-ai-probe') for p in plans) and len(plans) == 1
