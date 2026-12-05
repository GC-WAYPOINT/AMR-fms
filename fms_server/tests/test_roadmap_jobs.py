"""기존 작업 API→JobCoordinator→교통 허가→Order→진행률 통합 시험."""

import pytest
import math

from fms_server.task import JobError, JobStatus
from fms_server.tests.test_traffic import env  # noqa: F401 — 기존 실제 앱 fixture

BASE = '/api/v1/sites/hq/maps/f1/roadmap'


def enable(e):
    c = e['client']
    graph = c.post(BASE+'/generate', json={'map_version': e['version']})
    assert graph.status_code == 200, graph.text
    assert c.put(BASE, json=graph.json()).status_code == 200
    result = c.put(BASE+'/routing', json={'map_version': e['version'], 'use_for_jobs': True})
    assert result.status_code == 200, result.text


def test_existing_jobs_use_roadmap_and_count_only_commands(env):
    e = env
    enable(e)
    job = e['jobs'].create('hq', [{'type': 'move', 'target': 'east'}, {'type': 'move', 'target': 'west'}], 'R1')
    e['coord'].dispatch(job.job_id, 'R1')
    order = e['mqtt'].orders[-1]
    assert all(len(path) > 2 for path in job.traffic['roadmap']['paths'])
    assert len(job.traffic['sources']) == 2
    assert job.traffic['roadmap']['map_version'] == e['version']
    assert all(n.released for n in order.nodes)
    for node, nxt in zip(order.nodes, order.nodes[1:]):
        if node.node_id not in job.traffic['sources']:
            expected = math.atan2(nxt.position.y-node.position.y, nxt.position.x-node.position.x)
            assert node.position.theta == pytest.approx(expected)
    for i, node in enumerate(order.nodes):
        e['report']('R1', node.position.x, node.position.y, order=order, node=i)
        expected = sum(n.node_id in job.traffic['sources'] for n in order.nodes[:i+1])
        assert job.done_commands == expected
    e['report']('R1', 3, 7)
    assert job.status == JobStatus.SUCCESS
    assert job.done_commands == 2


def test_default_routing_unchanged_and_activation_persists(env):
    e = env
    job = e['jobs'].create('hq', [{'type': 'move', 'target': 'east'}], 'R1')
    e['coord'].dispatch(job.job_id, 'R1')
    assert len(e['mqtt'].orders[-1].nodes) == 1
    # 기존 경로 작업이 실행 중이면 전환을 거부한다.
    c = e['client']
    graph = c.post(BASE+'/generate', json={'map_version': e['version']}).json()
    assert c.put(BASE, json=graph).status_code == 200
    assert c.put(BASE+'/routing', json={'map_version': e['version'], 'use_for_jobs': True}).status_code == 409


def test_failed_roadmap_does_not_publish_partial_order(env):
    e = env
    enable(e)
    # 유효한 그래프가 있어도 주행 범위 밖의 출발 위치는 거부한다.
    e['report']('R1', -5, -5)
    job = e['jobs'].create('hq', [{'type': 'move', 'target': 'east'}], 'R1')
    before = len(e['mqtt'].orders)
    with pytest.raises(JobError):
        e['coord'].dispatch(job.job_id, 'R1')
    assert len(e['mqtt'].orders) == before


def test_zone_reservations_remain_active_with_roadmap(env):
    from fms_server.tests.test_traffic import add_zone
    e = env
    add_zone(e)
    e['version'] = e['registry'].map_store('hq').active_version('f1')
    enable(e)
    job = e['jobs'].create('hq', [{'type': 'move', 'target': 'east'}], 'R1')
    e['coord'].dispatch(job.job_id, 'R1')
    assert job.traffic['crossings']
    assert job.traffic['roadmap']
    assert len(job.traffic['sources']) == 1
    assert any(not n.released for n in e['mqtt'].orders[-1].nodes)


def test_reduces_stops_without_removing_original_commands_or_wait(env):
    e = env
    enable(e)
    job = e['jobs'].create('hq', [{'type': 'move', 'target': 'east'}, {'type': 'wait', 'duration': 2},
                                {'type': 'move', 'target': 'west'}], 'R1')
    e['coord'].dispatch(job.job_id, 'R1')
    order = e['mqtt'].orders[-1]
    paths = job.traffic['roadmap']['paths']
    assert len(order.nodes) < sum(len(path) for path in paths)
    originals = [n for n in order.nodes if n.node_id in job.traffic['sources']]
    assert len(originals) == 3
    assert [(n.position.x, n.position.y) for n in originals] == [(13, 3), (13, 3), (3, 7)]
    assert originals[1].action.action_type.value == 'WAIT'
    assert originals[1].action.duration == 2
    assert sorted(job.traffic['sources'].values()) == [0, 1, 2]


def test_shared_db_graph_routing_keeps_zone_gate_grants(env, monkeypatch):
    from fms_server.appdb import AppDb
    from fms_server.main import app
    from fms_server.tests.test_traffic import add_zone
    e = env
    add_zone(e)
    e['version'] = e['registry'].map_store('hq').active_version('f1')
    db = AppDb(e['tmp'])
    try:
        monkeypatch.setattr(app.state, 'db', db)
        e['coord'].traffic.app_db = db

        def independent_connection(*args, **kwargs):
            raise AssertionError('공유 DB 대신 새 연결을 열었습니다.')

        monkeypatch.setattr('fms_server.roadmaps.AppDb', independent_connection)
        enable(e)
        job = e['jobs'].create('hq', [{'type': 'move', 'target': 'east'}], 'R1')
        e['coord'].dispatch(job.job_id, 'R1')
        order = e['mqtt'].orders[-1]
        assert job.traffic['roadmap']['paths']
        assert job.traffic['crossings']
        assert len(job.traffic['sources']) == 1
        assert any(not n.released for n in order.nodes)
        assert db.query('SELECT count(*) FROM roadmap_edge')[0][0] > 0
    finally:
        e['coord'].traffic.app_db = None
        db.close()


@pytest.mark.parametrize('saved_but_disabled', [True, False])
def test_disabled_or_new_version_keeps_zone_gates_without_graph_load(env, monkeypatch, saved_but_disabled):
    from fms_server.roadmaps import RoadmapStore
    from fms_server.tests.test_traffic import add_zone
    e = env
    if not saved_but_disabled:
        # 이전 버전의 활성화 설정을 새 맵 버전에 가져오지 않는다.
        enable(e)
    add_zone(e)
    e['version'] = e['registry'].map_store('hq').active_version('f1')
    if saved_but_disabled:
        graph = e['client'].post(BASE+'/generate', json={'map_version': e['version']}).json()
        assert e['client'].put(BASE, json=graph).status_code == 200

    def forbidden_graph_work(*args, **kwargs):
        raise AssertionError('비활성 경로에서 전체 그래프나 주행 격자를 읽었습니다.')

    monkeypatch.setattr(RoadmapStore, 'load', forbidden_graph_work)
    monkeypatch.setattr('fms_server.roadmap_jobs.walkable', forbidden_graph_work)
    job = e['jobs'].create('hq', [{'type': 'move', 'target': 'east'}], 'R1')
    e['coord'].dispatch(job.job_id, 'R1')
    order = e['mqtt'].orders[-1]
    assert job.traffic['crossings']
    assert not job.traffic.get('roadmap')
    assert len(job.traffic['sources']) == 1
    assert any(not node.released for node in order.nodes)
    assert order.nodes[-1].position.x == 13
