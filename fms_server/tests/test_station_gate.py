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
    assert [(n.position.x, n.position.y) for n in nodes] == [(8, 8), (8, 5)]   # 대기 지점 node 가 앞에 들어간다
    assert released(a) == [True, True]                                          # 비어 있어 끝까지 허가
    assert [l['robot'] for l in e['coord'].traffic.station_lease_list('hq')] == ['R1']

    b = go(e, 'R3')
    assert released(b) == [True, False]                                         # 대기 지점까지만
    assert b.traffic['waiting'].startswith('S 사용 중') and b.traffic['blocked_by'] == 'R1'
    edges = e['coord'].traffic.wait_graph()
    assert any(x['from'] == 'R3' and x['to'] == 'R1' and x['resource'].startswith('location:') for x in edges)

    e['report']('R1', 8, 5, latest(a), node=1)                                  # R1 이 S 에 도착해 작업을 마쳤다
    finish(e, a)
    e['coord'].tick_traffic()
    assert released(b) == [True, False]                                         # 아직 S 에 서 있다
    assert b.traffic['blocked_by'] == 'R1'
    e['report']('R1', 13, 7)                                                    # 비켰다
    e['coord'].tick_traffic()
    assert released(b) == [True, True]
    assert [l['robot'] for l in e['coord'].traffic.station_lease_list('hq')] == ['R3']
    assert not b.traffic.get('location_wait')


def test_idle_robot_on_location_is_asked_to_move_aside(station):
    e = station
    e['report']('R2', 8, 5.3, velocity=0.6)                                     # 지나가는 중이면 막지 않는다
    a = go(e, 'R1')
    assert released(a) == [True, True]
    finish(e, a)
    e['report']('R2', 8, 5.3)                                                   # 작업 없이 S 위에 서 있다
    b = go(e, 'R3')
    assert released(b) == [True, False] and b.traffic['blocked_by'] == 'R2'
    assert ('hq', 'R2') in e['coord'].traffic.aside_requests


def test_passing_location_node_releases_lease(station):
    e = station
    job = e['jobs'].create('hq', [dict(type='move', target='S'), dict(type='move', target='east')], 'R1')
    e['coord'].dispatch(job.job_id)
    assert [(n.position.x, n.position.y) for n in latest(job).nodes] == [(8, 8), (8, 5), (13, 3)]
    e['report']('R1', 9, 4, latest(job), node=2)                                # S node 를 지났다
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
