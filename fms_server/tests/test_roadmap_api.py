"""실제 앱을 통해 생성 초안·명시적 저장·버전 충돌·권한을 검증한다."""
import io
import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from fms_server.main import app
from fms_server.sites import SiteRegistry
from fms_server.tests.factories import upload_map


@pytest.fixture
def env(tmp_path):
    with TestClient(app) as client:
        registry = SiteRegistry(tmp_path)
        app.state.sites = registry
        app.state.coordinator._registry = registry
        app.state.job_coordinator._registry = registry
        app.state.job_coordinator.traffic.registry = registry
        app.state.broadcaster._registry = registry
        client.post('/api/v1/sites', json={'site_id': 's', 'name': '시험'})
        grid = np.zeros((70, 120), dtype=np.uint8)
        grid[10:60, 10:110] = 255
        png = io.BytesIO()
        Image.fromarray(grid).save(png, format='PNG')
        meta = {'image': 'grid.png', 'resolution': 0.1, 'width_px': 120, 'height_px': 70}
        result = upload_map(client, '/api/v1/sites/s/maps', {'map_id': 'm', 'activate': 'true'},
                            [('files', ('fms_map.json', json.dumps(meta).encode(), 'application/json')),
                             ('files', ('grid.png', png.getvalue(), 'image/png'))])
        assert result.status_code == 200, result.text
        yield client, result.json()['version'], tmp_path


def test_api_preview_save_restore_plan_and_invalid_inputs(env):
    client, version, root = env
    url = '/api/v1/sites/s/maps/m/roadmap'
    assert client.get(url).status_code == 404
    generated = client.post(url+'/generate', json={'map_version': version})
    assert generated.status_code == 200, generated.text
    graph = generated.json()
    assert client.get(url).status_code == 404  # 초안은 저장하지 않는다.
    assert client.put(url, json=graph).status_code == 200
    assert client.get(url).json() == graph
    body = {'map_version': version, 'start': graph['nodes'][0]['node_id'], 'goal': graph['nodes'][-1]['node_id']}
    planned = client.post(url+'/plan', json=body)
    assert planned.status_code == 200, planned.text
    assert planned.json()['reserved'] is False
    assert planned.json()['path'][0] == body['start']
    assert (root/'fms.db').is_file()
    assert client.post(url+'/plan', json={**body, 'edge_delays': {'unknown': 5}}).status_code == 422
    assert client.post(url+'/generate', json={'map_version': 'old'}).status_code == 409
    assert client.put(url, json={**graph, 'map_version': 'old'}).status_code == 409
    assert client.post(url+'/generate', json={'map_version': version, 'robot_width': -1}).status_code == 422
    assert client.put(url, json={**graph, 'map_id': 'other'}).status_code == 422
    bad = json.loads(json.dumps(graph))
    bad['nodes'][0].update(x=-100, y=-100)
    assert client.put(url, json=bad).status_code == 422
    assert client.get(url).json() == graph  # 실패한 변경은 이전 그래프 보존.
    traffic = app.state.job_coordinator.traffic
    traffic.data['leases']['test'] = {'map': traffic.key('s', 'm')}
    try:
        assert client.put(url, json=graph).status_code == 409
    finally:
        del traffic.data['leases']['test']
    # 초안 생성 후 목적지가 추가되면 누락된 매핑을 경고 목록 제거로 우회할 수 없다.
    created = client.post('/api/v1/sites/s/locations', json={'name': 'new', 'map_id': 'm', 'x': 5, 'y': 3})
    assert created.status_code == 200, created.text
    assert client.put(url, json=graph).status_code == 422
    assert client.post('/api/v1/sites/missing/maps/m/roadmap/generate', json={'map_version': version}).status_code == 404


def test_roadmap_write_requires_admin_when_auth_enabled(env):
    client, version, _ = env
    original = app.state.settings
    try:
        from dataclasses import replace
        app.state.settings = replace(original, auth=True)
        admin = app.state.auth.create('roadmap-admin', 'admin')
        operator = app.state.auth.create('roadmap-operator', 'operator')
        viewer = app.state.auth.create('roadmap-viewer', 'viewer')
        url = '/api/v1/sites/s/maps/m/roadmap/generate'
        assert client.post(url, json={'map_version': version}).status_code == 401
        assert client.post(url, json={'map_version': version}, headers={'Authorization': f'Bearer {viewer}'}).status_code == 403
        assert client.post(url, json={'map_version': version}, headers={'Authorization': f'Bearer {operator}'}).status_code == 403
        assert client.post(url, json={'map_version': version}, headers={'Authorization': f'Bearer {admin}'}).status_code == 200
    finally:
        app.state.settings = original


def test_api_and_job_coordinator_use_lifespan_db_and_canonical_schema(env, monkeypatch):
    from fms_server.appdb import AppDb
    from fms_server.roadmaps import RoadmapStore
    client, version, root = env
    assert app.state.job_coordinator.traffic.app_db is app.state.db
    db = AppDb(root)
    try:
        monkeypatch.setattr(app.state, 'db', db)

        def independent_connection(*args, **kwargs):
            raise AssertionError('공유 DB 대신 새 연결을 열었습니다.')

        monkeypatch.setattr('fms_server.roadmaps.AppDb', independent_connection)
        url = '/api/v1/sites/s/maps/m/roadmap'
        graph = client.post(url+'/generate', json={'map_version': version}).json()
        assert client.get(url).status_code == 404
        assert client.put(url, json=graph).status_code == 200
        assert client.get(url).json() == graph
        assert db.query('SELECT count(*) FROM roadmap_node')[0][0] == len(graph['nodes'])
        assert db.query('SELECT count(*) FROM roadmap_edge')[0][0] == len(graph['edges'])
        assert db.query('SELECT count(*) FROM roadmap_metadata')[0][0] == 1
        assert db.query('SELECT count(*) FROM item')[0][0] == 0
        assert RoadmapStore(root, app_db=db).load('m', version).model_dump() == graph
    finally:
        db.close()


def test_validate_collects_all_issues_without_saving(env):
    """FR-A-08 저장 전 검사: 고립 노드·벽 통과·과대 폭·목적지 매핑을 모두 모아 보이고 저장하지 않는다."""
    client, version, _ = env
    url = '/api/v1/sites/s/maps/m/roadmap'
    graph = client.post(url+'/generate', json={'map_version': version}).json()
    ok = client.post(url+'/validate', json=graph)
    assert ok.status_code == 200 and ok.json() == {'ok': True, 'components': 1, 'issues': []}
    bad = json.loads(json.dumps(graph))
    bad['nodes'].append({'node_id': 'lonely', 'x': 5.0, 'y': 3.0, 'source': 'MANUAL'})
    bad['nodes'].append({'node_id': 'wall', 'x': 0.2, 'y': 0.2, 'source': 'MANUAL'})
    first = bad['nodes'][0]
    bad['edges'].append({'edge_id': 'wide', 'from_node': first['node_id'], 'to_node': 'lonely', 'source': 'MANUAL',
                         'length': 50, 'width': 30})
    result = client.post(url+'/validate', json=bad).json()
    kinds = {i['kind'] for i in result['issues']}
    assert result['ok'] is False and {'NODE_BLOCKED', 'ISOLATED'} <= kinds
    assert any(i.get('edge_id') == 'wide' and i['kind'] in ('EDGE_TOO_WIDE', 'EDGE_BLOCKED') for i in result['issues'])
    assert client.get(url).status_code == 404                                    # 저장하지 않았다
    created = client.post('/api/v1/sites/s/locations', json={'name': 'new', 'map_id': 'm', 'x': 5, 'y': 3})
    assert created.status_code == 200
    assert 'LOCATION_UNMAPPED' in {i['kind'] for i in client.post(url+'/validate', json=graph).json()['issues']}
