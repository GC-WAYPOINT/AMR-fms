"""실제 앱·작업 배정·보고로 예약 전략과 안전 해제·복원을 검증한다."""
import json
from types import SimpleNamespace

import pytest

from common.schemas import Order
from fms_server.task import JobStatus, JobError
from fms_server.tests.test_traffic import env  # noqa: F401

BASE = '/api/v1/sites/hq/maps/f1'


def enable(e, lookahead=3):
    points = {'a':(3,3),'l':(3,5),'x':(5,5),'y':(11,5),'r':(13,5),
              'b':(13,3),'c':(13,7),'d':(3,7)}
    pairs = [('a','l'),('l','x'),('x','y'),('y','r'),('r','b'),('c','r'),('l','d')]
    import math
    graph = dict(map_id='f1',map_version=e['version'],robot_width=.5,use_for_jobs=True,
                 nodes=[dict(node_id=k,x=x,y=y) for k,(x,y) in points.items()],
                 edges=[dict(edge_id=a+b,from_node=a,to_node=b,length=math.dist(points[a],points[b]),
                             width=1.5,single_occupancy=(a,b)==('x','y')) for a,b in pairs],
                 locations={'east':'b','west':'d'})
    response = e['client'].put(BASE+'/roadmap',json=graph)
    assert response.status_code == 200, response.text
    response = e['client'].put(BASE+'/traffic',json={'traffic_control':'RESERVATION','lookahead_nodes':lookahead})
    assert response.status_code == 200, response.text


def dispatch(e, robot='R1', target='east'):
    job = e['jobs'].create('hq',[{'type':'move','target':target}],robot)
    e['coord'].dispatch(job.job_id,robot)
    return job, Order.model_validate(job.order_snapshot)


def advance_clock(e, monkeypatch):
    future = max(p.start_at for p in e['coord'].traffic.reservations.table.plans())+10000
    monkeypatch.setattr('fms_server.reservation_strategy.time',SimpleNamespace(time=lambda:future))


def finish(e, job):
    order = Order.model_validate(job.order_snapshot)
    for index in range(len(order.nodes)):
        order = Order.model_validate(job.order_snapshot)
        node = order.nodes[index]
        assert node.released, '미허가 노드를 통과한 가짜 보고를 만들지 않습니다.'
        e['report'](job.robot_id,node.position.x,node.position.y,order=order,node=index)
    last = order.nodes[-1].position
    e['report'](job.robot_id,last.x,last.y)


def test_api_default_selection_read_only_snapshot_and_preserved_floor_limit(env):
    e = env
    assert e['client'].get(BASE+'/traffic').json()['traffic_control'] == 'ZONE'
    assert e['client'].get('/api/v1/traffic/reservations',params={'map_id':'f1'}).json()['items'] == []
    e['coord'].traffic.set_limit('hq','f1',2)
    assert e['client'].put(BASE+'/traffic',json={'traffic_control':'RESERVATION'}).status_code == 409
    enable(e)
    assert e['client'].get(BASE+'/traffic').json()['max_moving_robots'] == 2
    job, order = dispatch(e)
    assert [n.released for n in order.nodes] == [i<3 for i in range(len(order.nodes))]
    assert len(order.nodes) > 3  # 예약 자원 경계는 직선 중간점 축소로 없애지 않는다.
    assert all(n.reserved_window is not None for n in order.nodes)
    before = e['coord'].traffic.reservations.table.plans()
    response = e['client'].get('/api/v1/traffic/reservations',params={'map_id':'f1'})
    assert response.status_code == 200, response.text
    data = response.json()
    assert {i['kind'] for i in data['items']} == {'NODE','EDGE'}
    assert all(i['robot_id'] == 'R1' and i['map_version'] == e['version'] for i in data['items'])
    assert all(len(i['geometry']) in (1, 2) for i in data['items'])       # 뷰어 표시용 좌표 (SIM-16)
    uid = e['registry'].map_store('hq').map_uid('f1')
    by_uid = e['client'].get('/api/v1/traffic/reservations',params={'map_uid':uid})
    assert by_uid.status_code == 200 and len(by_uid.json()['items']) == len(data['items'])
    assert e['client'].get('/api/v1/traffic/reservations',params={'map_uid':'nope'}).status_code == 404
    assert e['client'].get('/api/v1/traffic/reservations').status_code == 422
    assert e['coord'].traffic.reservations.table.plans() == before
    for query in ({'horizon_s':0},{'horizon_s':'nan'},{'horizon_s':3601}):
        assert e['client'].get(BASE+'/traffic/reservations',params=query).status_code == 422
    assert e['client'].put(BASE+'/traffic',json={'traffic_control':'ZONE'}).status_code == 409
    assert e['client'].put(BASE+'/roadmap/routing',json={'map_version':e['version'],'use_for_jobs':False}).status_code == 409
    finish(e,job)
    assert job.status == JobStatus.SUCCESS and job.done_commands == 1
    assert not e['coord'].traffic.reservations.table.plans()
    assert e['client'].get(BASE+'/traffic/reservations').json()['items'] == []
    assert e['client'].put(BASE+'/traffic',json={'traffic_control':'ZONE'}).status_code == 200


def test_waiting_robot_is_not_released_by_clock_expiry_and_can_depart_after_real_completion(env, monkeypatch):
    e = env
    enable(e)
    first, _ = dispatch(e)
    second, waiting = dispatch(e,'R2','west')
    assert not any(n.released for n in waiting.nodes)
    assert second.traffic['reservation']['start_at'] > second.traffic['reservation']['requested_at']
    advance_clock(e,monkeypatch)
    e['coord'].tick_traffic()
    assert not any(n['released'] for n in second.order_snapshot['nodes'])
    assert len(e['coord'].traffic.reservations.table.plans()) == 2
    finish(e,first)
    assert first.status == JobStatus.SUCCESS
    latest = Order.model_validate(second.order_snapshot)
    assert [n.released for n in latest.nodes] == [i<3 for i in range(len(latest.nodes))]
    assert latest.order_update_id > waiting.order_update_id
    finish(e,second)
    assert second.status == JobStatus.SUCCESS and second.done_commands == 1
    assert not e['coord'].traffic.reservations.table.plans()


def test_restart_retains_possible_published_permissions(env, monkeypatch):
    from fms_server.traffic import TrafficController
    e = env
    enable(e)
    first, _ = dispatch(e)
    original = first.traffic['reservation']
    restored = TrafficController(e['registry'],e['fleet'],e['jobs'])
    e['coord']._traffic = restored
    assert restored.options('hq','f1')['traffic_control'] == 'RESERVATION'
    assert restored.reservations.table.plans()[0].snapshot() == original
    second, order = dispatch(e,'R2','west')
    advance_clock(e,monkeypatch)
    e['coord'].tick_traffic()
    assert not any(n['released'] for n in second.order_snapshot['nodes'])
    assert first.traffic['reservation']['released']


def test_cancel_unconfirmed_and_stale_state_cannot_free_reservations(env, monkeypatch):
    e = env
    enable(e)
    job, order = dispatch(e)
    e['report']('R1',3,3,order=order,node=0)
    e['coord'].cancel(job.job_id)
    advance_clock(e,monkeypatch)
    e['coord'].tick_traffic()
    assert e['coord'].traffic.reservations.table.plans()
    with pytest.raises(JobError):
        e['coord'].delete(job.job_id)
    e['report']('R1',3,3)
    assert job.status == JobStatus.CANCELED
    assert not e['coord'].traffic.reservations.table.plans()


def test_uncertain_publish_keeps_permissions_and_blocks_following_robot(env, monkeypatch):
    e = env
    enable(e)
    def failed_publish(order):
        raise OSError('발행 확인 불가')
    monkeypatch.setattr(e['mqtt'],'publish_order',failed_publish)
    first, _ = dispatch(e)
    assert first.status == JobStatus.ASSIGNED and first.error
    assert first.traffic['reservation']['released']
    second, _ = dispatch(e,'R2','west')
    advance_clock(e,monkeypatch)
    e['coord'].tick_traffic()
    assert not any(n['released'] for n in second.order_snapshot['nodes'])


def test_snapshot_log_is_rate_limited_and_contains_resource_windows(env):
    e = env
    enable(e)
    dispatch(e)
    strategy = e['coord'].traffic.reservations
    strategy.last_snapshot = 0
    strategy.record_snapshot(100.)
    before = strategy.snapshot_path.read_bytes()
    strategy.record_snapshot(100.5)
    assert strategy.snapshot_path.read_bytes() == before
    rows = [json.loads(line) for line in before.decode().splitlines()]
    assert rows and all({'ts','resource','robot_id','enter','exit','released'} <= r.keys() for r in rows)


def test_strategy_change_rejects_active_uncontrolled_order_and_invalid_values(env):
    e = env
    dispatch(e)
    for body in ({'traffic_control':'RESERVATION'},{'safety_margin_sec':1.}):
        assert e['client'].put(BASE+'/traffic',json=body).status_code == 409
    for body in ({'traffic_control':'NONE'},{'safety_margin_sec':-1},{'safety_margin_sec':True}):
        assert e['client'].put(BASE+'/traffic',json=body).status_code == 422


def test_stale_terminal_report_and_wrong_map_cannot_free_a_usage_permission(env):
    import time
    e = env
    enable(e)
    job, _ = dispatch(e)
    job.status = JobStatus.FAILED
    e['fleet'].get('R1').last_state_at = time.time()-100
    e['coord'].traffic.reconcile()
    assert e['coord'].traffic.reservations.table.plans()
    e['report']('R1',3,3,map_version='unknown')
    assert e['coord'].traffic.reservations.table.plans()
    e['report']('R1',3,3)
    assert not e['coord'].traffic.reservations.table.plans()


def test_reservation_strategy_preserves_existing_gate_permissions_and_covers_the_gate_path(env):
    from fms_server.tests.test_traffic import add_zone
    e = env
    add_zone(e)
    e['version'] = e['registry'].map_store('hq').active_version('f1')
    enable(e)
    job, order = dispatch(e)
    assert job.traffic['crossings']
    assert any(not n.released for n in order.nodes)
    assert any(s.resource.startswith('gate-segment:') for s in e['coord'].traffic.reservations.table.plans()[0].slots)
    items = e['client'].get(BASE+'/traffic/reservations').json()['items']
    assert items and any(i['admitted'] for i in items) and any(not i['released'] for i in items)
    through = max(n.sequence_id for n in order.nodes if n.released)
    assert all(not i['released'] or i['entry_seq']<=through for i in items)


def test_strategy_selection_requires_admin_and_snapshot_can_be_read_by_operator(env):
    from dataclasses import replace
    from fms_server.main import app
    e = env
    enable(e)
    original = app.state.settings
    try:
        app.state.settings = replace(original,auth=True)
        admin = app.state.auth.create('reservation-admin','admin')
        operator = app.state.auth.create('reservation-operator','operator')
        url = BASE+'/traffic'
        assert e['client'].put(url,json={'traffic_control':'ZONE'}).status_code == 401
        assert e['client'].put(url,json={'traffic_control':'ZONE'},headers={'Authorization':f'Bearer {operator}'}).status_code == 403
        assert e['client'].put(url,json={'traffic_control':'ZONE'},headers={'Authorization':f'Bearer {admin}'}).status_code == 200
        assert e['client'].get(BASE+'/traffic/reservations',headers={'Authorization':f'Bearer {operator}'}).status_code == 200
    finally:
        app.state.settings = original


def test_unsupported_fixed_motion_is_rejected_without_publishing_or_partial_reservations(env):
    e = env
    enable(e)
    job = e['jobs'].create('hq',[{'type':'parking','target':'east',
                                'params':{'entry':'FORWARD','undock_distance':.5}}],'R1')
    before = len(e['mqtt'].orders)
    with pytest.raises(JobError):
        e['coord'].dispatch(job.job_id,'R1')
    assert job.status == JobStatus.PENDING
    assert not e['coord'].traffic.reservations.table.plans()
    assert len(e['mqtt'].orders) == before


def test_restart_between_permission_save_and_assigned_save_keeps_same_order(env):
    from fms_server.traffic import TrafficController
    e = env
    enable(e)
    job, order = dispatch(e)
    job.status = JobStatus.PENDING
    for node in job.order_snapshot['nodes']:
        node['released'] = False
    e['jobs'].save(job)
    e['coord']._traffic = TrafficController(e['registry'],e['fleet'],e['jobs'])
    assert job.status == JobStatus.ASSIGNED
    assert job.order_id == order.order_id
    e['coord'].tick_traffic()
    assert job.order_id == order.order_id
    assert [n['released'] for n in job.order_snapshot['nodes']] == [n.released for n in order.nodes]


def test_late_robot_replans_following_windows_without_widening_permission(env, monkeypatch):
    """FR-S-08: 진행이 예약보다 늦으면 뒤 시간창을 미루고 이벤트를 남긴다. 통행권 경계는 그대로다."""
    from fms_server.events import EventLog
    e = env
    events = EventLog(e['tmp'] / 'ev')
    e['coord'].traffic.events = events
    try:
        enable(e)
        job, order = dispatch(e)
        e['report']('R1', order.nodes[0].position.x, order.nodes[0].position.y, order=order, node=0)
        strategy = e['coord'].traffic.reservations
        before = strategy._plan(job)
        late = max(s.expected_enter for s in before.slots) + 30
        released = [n.released for n in Order.model_validate(job.order_snapshot).nodes]
        strategy.reconcile(late)
        after = strategy._plan(job)
        assert after.grant_end == before.grant_end and after.held_slots == before.held_slots
        future = [i for i in range(len(before.slots)) if i not in before.held_slots and i not in before.cleared_slots]
        assert future and all(after.slots[i].enter > before.slots[i].enter for i in future)
        assert job.traffic['replans'] == 1 and job.traffic['reservation'] == after.snapshot()
        assert [n.released for n in Order.model_validate(job.order_snapshot).nodes] == released
        strategy.reconcile(late)                                                  # 같은 지연은 다시 세지 않는다
        assert job.traffic['replans'] == 1
        assert len(events.query(kind='traffic.reservation_replanned')) == 1
    finally:
        events.stop()
