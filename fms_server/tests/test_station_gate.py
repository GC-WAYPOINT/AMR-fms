"""FR-S-24 location 대기 지점·동시 접근 제한: 사용 중이면 대기 지점까지만 허가, 상한 넘는 작업은 배정 보류."""
import pytest

from fms_server.task import JobStatus
from fms_server.tests.test_traffic import env, latest  # noqa: F401  (fixture)

LOC = '/api/v1/sites/hq/locations'


@pytest.fixture
def station(env):
    """스테이션 S (8,5) 와 대기 지점 SW (8,8). 점유 존 없음."""
    store = env['registry'].location_store('hq')
    store.create('S', 'f1', 8, 5, 0, 'station')
    store.create('SW', 'f1', 8, 8, 0, 'waypoint')
    r = env['client'].put(LOC + '/S', json={'wait_point': 'SW'})
    assert r.status_code == 200, r.text
    assert r.json()['wait_point'] == 'SW'
    return env


def go(e, rid, target='S'):
    job = e['jobs'].create('hq', [dict(type='move', target=target)], rid)
    e['coord'].dispatch(job.job_id)
    return job


def released(job):
    return [n.released for n in latest(job).nodes]


def finish(e, job):
    with e['coord'].lock:
        e['coord']._finish(job, JobStatus.SUCCESS, None)


def test_location_api_wait_point_rules(station):
    c = station['client']
    assert c.put(LOC + '/S', json={'wait_point': 'nowhere'}).status_code == 422
    assert c.put(LOC + '/S', json={'wait_point': 'S'}).status_code == 422
    assert c.put(LOC + '/S', json={'max_inbound': 99}).status_code == 422
    r = c.put(LOC + '/S', json={'max_inbound': 1})
    assert r.json()['wait_point'] == 'SW' and r.json()['max_inbound'] == 1      # 다른 필드는 그대로
    r = c.delete(LOC + '/SW')
    assert r.status_code == 422 and '대기 지점' in r.text
    assert c.put(LOC + '/SW', json={'name': 'SW2'}).status_code == 200
    assert c.get(LOC + '/S').json()['wait_point'] == 'SW2'                     # 이름을 바꾸면 따라간다
    r = c.put(LOC + '/S', json={'wait_point': '', 'max_inbound': 0})
    assert r.json()['wait_point'] is None and r.json()['max_inbound'] is None


def test_second_robot_waits_at_wait_point_until_location_frees(station):
    e = station
    a = go(e, 'R1')
    nodes = latest(a).nodes
    assert [(n.position.x, n.position.y) for n in nodes] == [(8, 5)]           # 비어 있으면 대기 지점을 거치지 않는다
    assert released(a) == [True]
    assert [l['robot'] for l in e['coord'].traffic.station_lease_list('hq')] == ['R1']

    b = go(e, 'R3')
    assert [(n.position.x, n.position.y) for n in latest(b).nodes] == [(8, 8), (8, 5)]   # 사용 중이면 대기 지점 node
    assert released(b) == [True, False]                                         # 대기 지점까지만
    assert b.traffic['waiting'].startswith('S 사용 중') and b.traffic['blocked_by'] == 'R1'
    edges = e['coord'].traffic.wait_graph()
    assert any(x['from'] == 'R3' and x['to'] == 'R1' and x['resource'].startswith('location:') for x in edges)

    e['report']('R1', 8, 5, latest(a), node=0)                                  # R1 이 S 에 도착해 작업을 마쳤다
    finish(e, a)
    e['coord'].tick_traffic()
    assert released(b) == [True, False]                                         # 아직 S 에 서 있다
    assert b.traffic['blocked_by'] == 'R1'
    e['report']('R1', 13, 7)                                                    # 비켰다
    e['coord'].tick_traffic()
    assert released(b) == [True, True]
    assert [l['robot'] for l in e['coord'].traffic.station_lease_list('hq')] == ['R3']
    assert not b.traffic.get('location_wait')


def test_robot_at_wait_point_goes_before_far_robot(station):
    """대기 지점에 먼저 와 선 로봇이 임대를 먼저 받는다 (멀리 있는 로봇이 잡고 대기 지점에서 막히지 않게)."""
    e = station
    a = go(e, 'R1')                       # S 사용
    b = go(e, 'R2')                       # 대기 지점 node 포함
    c = go(e, 'R3')                       # 대기 지점 node 포함
    e['report']('R3', 8, 8, latest(c), node=0)                                  # R3 가 먼저 대기 지점에 와 섰다
    e['report']('R1', 8, 5, latest(a), node=0)
    finish(e, a)
    e['report']('R1', 13, 7)                                                    # S 가 비었다
    e['coord'].tick_traffic()
    assert [l['robot'] for l in e['coord'].traffic.station_lease_list('hq')] == ['R3']
    assert released(c) == [True, True] and released(b) == [True, False]
    assert b.traffic['blocked_by'] == 'R3'


def test_location_taken_after_dispatch_holds_before_location_node(station):
    """대기 지점 없이 보냈는데 그사이 차면 location 바로 앞 node 까지만 허가한다."""
    e = station
    job = e['jobs'].create('hq', [dict(type='move', target='east'), dict(type='move', target='S')], 'R1')
    e['coord'].dispatch(job.job_id)
    assert [(n.position.x, n.position.y) for n in latest(job).nodes] == [(13, 3), (8, 5)]
    e['coord'].traffic.station_leases.clear()                                   # (허가 전 상태로 되돌려)
    e['report']('R2', 8, 5.2)                                                   # 그사이 다른 로봇이 S 위에 섰다
    order = latest(job)
    for n in order.nodes:
        n.released = False
    job.order_snapshot = order.model_dump(mode='json')
    e['coord'].tick_traffic()
    assert released(job) == [True, False] and '앞 node' in job.traffic['waiting']


def test_idle_robot_on_location_is_asked_to_move_aside(station):
    e = station
    e['report']('R2', 8, 5.3, velocity=0.6)                                     # 지나가는 중이면 막지 않는다
    a = go(e, 'R1')
    assert released(a) == [True]                                                # 비었다고 보고 대기 지점 없이 바로
    finish(e, a)
    e['report']('R2', 8, 5.3)                                                   # 작업 없이 S 위에 서 있다
    b = go(e, 'R3')
    assert released(b) == [True, False] and b.traffic['blocked_by'] == 'R2'
    assert ('hq', 'R2') in e['coord'].traffic.aside_requests


def test_passing_location_node_releases_lease(station):
    e = station
    job = e['jobs'].create('hq', [dict(type='move', target='S'), dict(type='move', target='east')], 'R1')
    e['coord'].dispatch(job.job_id)
    assert [(n.position.x, n.position.y) for n in latest(job).nodes] == [(8, 5), (13, 3)]
    e['report']('R1', 9, 4, latest(job), node=1)                                # S node 를 지났다
    e['coord'].tick_traffic()
    assert e['coord'].traffic.station_lease_list('hq') == []


def test_inbound_cap_holds_extra_jobs_for_any_strategy(station):
    e = station
    e['client'].put(LOC + '/S', json={'max_inbound': 1})
    for rid in ('R1', 'R2', 'R3'):
        p = e['fleet'].get(rid).state.pose
        e['report'](rid, p.x, p.y)
    j1 = e['jobs'].create('hq', [dict(type='move', target='S')], auto_assign=True)
    j2 = e['jobs'].create('hq', [dict(type='move', target='S')], auto_assign=True)
    e['coord'].allocate_pending()
    assert e['jobs'].get(j1.job_id).status == JobStatus.ASSIGNED
    second = e['jobs'].get(j2.job_id)
    assert second.status == JobStatus.PENDING and 'S 동시 접근 상한 (1/1)' in second.error


def test_zone_before_location_without_wait_node_does_not_crash(station):
    """대기 지점 node 없이 보낸 오더에 앞선 점유 존이 있어도 판단이 돈다 (st.wait=None 비교 회귀)."""
    e = station
    job = go(e, 'R1')
    st = job.traffic['stations'][0]
    assert st['wait'] is None
    job.traffic['crossings'] = [{'zone': 'z1', 'gate': 'g1', 'wait': 0, 'exit': None, 'bounds': (0, 0, 1, 0, 1, 1),
                                 'done': False}]
    e['coord'].traffic.station_leases.clear()
    through, wait = e['coord'].traffic._station_limit(job, latest(job), e['fleet'].get('R1').state)
    assert (through, wait) == (None, None)          # 앞 존 허가가 먼저 — 임대를 일찍 잡지 않는다


def test_reservation_wait_point_inserted_before_roadmap_and_held(env, monkeypatch):
    """RESERVATION 에서도 FR-S-24: location 이 사용 중이면 대기 지점 node 를 로드맵 확장 전에 넣고 거기까지만 허가한다."""
    from common.schemas import Order
    from fms_server.tests.test_reservation_strategy import advance_clock, enable
    e = env
    enable(e)
    e['registry'].location_store('hq').create('EW', 'f1', 13, 7, 0, 'waypoint')   # 로드맵 node c
    r = e['client'].put(LOC + '/east', json={'wait_point': 'EW'})
    assert r.status_code == 200, r.text
    e['report']('R1', 3, 3)
    e['report']('R2', 3, 7)                                                   # 로드맵 node d (R1 경로 밖)
    a = go(e, 'R1', 'east')
    assert not any(n.node_id.endswith('-station-wait') for n in Order.model_validate(a.order_snapshot).nodes)
    advance_clock(e, monkeypatch)       # 예약 출발 시각이 지나야 허가(와 location 임대)를 계산한다
    e['coord'].tick_traffic()
    assert [l['robot'] for l in e['coord'].traffic.station_lease_list('hq')] == ['R1']
    b = go(e, 'R2', 'east')
    order = Order.model_validate(b.order_snapshot)
    ids = [n.node_id for n in order.nodes]
    wait = next(i for i, n in enumerate(ids) if n.endswith('-station-wait'))
    st = b.traffic['stations'][0]
    assert (st['location'], st['wait']) == ('east', wait) and st['node'] > wait
    assert (order.nodes[wait].position.x, order.nodes[wait].position.y) == (13, 7)
    assert not order.nodes[st['node']].released                              # location node 는 아직
    e['coord'].tick_traffic()
    held = Order.model_validate(b.order_snapshot)
    assert max((n.sequence_id for n in held.nodes if n.released), default=-1) <= wait   # 대기 지점까지만
    assert list(b.traffic['sources'].values()) == [0]                        # 대기 node 는 명령 진행률에 안 센다
