"""#3: 영향 확인·참조 차단·정리 원자성·프리셋 정합성·7일 보관."""
import dataclasses
import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from fms_server.appdb import AppDb
from fms_server.auth import AuthStore
from fms_server.main import app
from fms_server.map_deletion import MapTrash, RETENTION_SECONDS
from fms_server.presets import PresetStore
from fms_server.task import JobStatus
from fms_server.tests.test_traffic import env  # noqa: F401

URL='/api/v1/sites/hq/maps/f1'


@pytest.fixture
def case(env,tmp_path):
    e=env;s=app.state
    original_db,original_presets=s.db,s.presets
    s.db=AppDb(tmp_path/'business');s.presets=PresetStore(tmp_path)
    for rid in list(e['registry'].get_site('hq').robots):e['registry'].unregister_robot('hq',rid)
    e['state']=s
    yield e
    s.db.close();s.db=original_db;s.presets=original_presets


def preview(e):
    r=e['client'].get(URL+'/delete-preview');assert r.status_code==200,r.text
    return r.json()


def remove(e,p=None,**kw):
    p=p or preview(e)
    return e['client'].request('DELETE',URL,json={'name':p['name'],'preview_token':p['preview_token'],**kw})


def preset(e):
    return e['state'].presets.save('hq','동쪽 작업',[{'type':'move','target':'east'}],e['registry'])


def test_preview_is_read_only_and_shows_impacted_presets(case):
    e=case;p=preset(e);maps=e['registry'].map_store('hq')
    before=(maps._map_dir('f1')/'active').read_bytes()
    d=preview(e)
    assert d['can_delete'] and d['counts']['locations']==2 and d['counts']['presets']==1
    assert d['presets']==[{'preset_id':p['preset_id'],'name':p['name']}]
    assert (maps._map_dir('f1')/'active').read_bytes()==before


def test_registered_robot_blocks_delete_without_changing_map(case):
    e=case;e['registry'].register_robot('hq','R1','f1')
    d=preview(e)
    assert not d['can_delete'] and any(b['kind']=='robots' for b in d['blockers'])
    assert remove(e,d).status_code==409
    assert e['registry'].map_store('hq').get_map('f1')


def test_later_stage_of_active_multifloor_job_blocks_delete(case):
    e=case;j=e['jobs'].create('hq',[{'type':'move','target':'east'}])
    j.status=JobStatus.WORKING;j.commands=[];j.plan=[{'t':'ride','from_map':'other','to_map':'f1'}]
    e['jobs'].save(j)
    assert any(b['kind']=='jobs' for b in preview(e)['blockers'])
    assert remove(e).status_code==409


def test_residual_traffic_lease_blocks_delete(case):
    e=case;e['coord'].traffic.data['leases']['orphan']={'map':'hq/f1','kind':'zone'}
    assert any(b['kind']=='traffic' for b in preview(e)['blockers'])
    assert remove(e).status_code==409


def test_elevator_reference_blocks_delete(case):
    e=case;path=e['registry']._site_dir('hq')/'elevators.json'
    path.write_text(json.dumps({'elevators':{'L1':{'name':'L1','stops':[{'map_id':'f1','zone_id':'lift'}]}}}))
    assert any(b['kind']=='elevators' for b in preview(e)['blockers'])
    assert remove(e).status_code==409


def test_door_reference_blocks_delete(case):
    from fms_server.tests.test_autodoor import door_body
    e=case;r=e['client'].post(URL+'/zones',json=door_body(e['version']))
    assert r.status_code==200,r.text
    assert any(b['kind']=='doors' for b in preview(e)['blockers'])


@pytest.mark.parametrize('kind',['container','mission','slot_lock'])
def test_business_data_is_preserved_and_blocks_delete(case,kind):
    e=case;db=e['state'].db
    with db.transaction() as conn:
        if kind=='container':
            conn.execute("INSERT INTO container(container_id,site_id,status,location_id) VALUES ('BOX','hq','EMPTY','east')")
        else:
            cur=conn.execute("INSERT INTO mission(site_id,map_id,mission_type,station_location_id,status) VALUES ('hq','f1','SUPPLY','east',?)",('PENDING' if kind=='mission' else 'COMPLETED',))
            if kind=='slot_lock':conn.execute("INSERT INTO slot_lock VALUES ('hq','east',?,0)",(cur.lastrowid,))
    assert remove(e).status_code==409
    assert db.query(f'SELECT COUNT(*) FROM {kind}')[0][0]==1


def test_name_and_stale_preview_are_rejected(case):
    e=case;d=preview(e)
    assert remove(e,d,name='wrong').status_code==409
    e['registry'].location_store('hq').create('추가','f1',2,2)
    assert remove(e,d).status_code==409
    assert e['registry'].map_store('hq').get_map('f1')


def test_delete_archives_versions_cancels_unstarted_and_marks_preset_broken(case):
    e=case;p=preset(e);db=e['state'].db;traffic=e['coord'].traffic
    pending=e['jobs'].create('hq',[{'type':'move','target':'east'}])
    planned=e['jobs'].create('hq',[{'type':'move','target':'west'}]);planned.status=JobStatus.PLANNED
    planned.planned_robot='R1';e['jobs'].save(planned)
    traffic.set_options('hq','f1',lookahead_nodes=2);traffic.set_limit('hq','f1',2)
    with db.transaction() as conn:
        conn.execute("INSERT INTO roadmap_node VALUES ('f1','v','n',1,1,'PASS',0,1,'AUTO')")
        conn.execute("INSERT INTO roadmap_metadata VALUES ('f1','v','{}')")
    result=remove(e);assert result.status_code==200,result.text
    entry=e['registry']._sites_root.parent/'trash'/result.json()['trash_entry']
    assert (entry/'map'/'active').is_file() and (entry/'related.json').is_file()
    assert e['registry'].map_store('hq').list_maps()==[] and e['registry'].location_store('hq').list()==[]
    for j in (pending,planned):
        current=e['jobs'].get(j.job_id)
        assert current.status==JobStatus.CANCELED and current.error=='맵 삭제' and current.planned_robot is None
    assert 'hq/f1' not in traffic.data['options'] and 'hq/f1' not in traffic.data['limits']
    assert db.query('SELECT COUNT(*) FROM roadmap_node')[0][0]==0
    statuses=e['client'].get('/api/v1/sites/hq/presets').json()
    assert statuses[0]['status']=='broken' and statuses[0]['missing_locations']==['east']
    assert e['client'].post(f'/api/v1/sites/hq/presets/{p["preset_id"]}/publish',json={}).status_code==422
    events=e['state'].events.query(site='hq',kind='map.deleted')
    assert any(r['data']['map_id']=='f1' for r in events)


def test_database_failure_restores_files_jobs_and_map(case,monkeypatch):
    e=case;j=e['jobs'].create('hq',[{'type':'move','target':'east'}])
    path=e['registry'].location_store('hq')._path;before=path.read_bytes()
    @contextmanager
    def fail():raise RuntimeError('injected database failure');yield
    monkeypatch.setattr(e['state'].db,'transaction',fail)
    with pytest.raises(RuntimeError,match='injected'):remove(e)
    assert e['registry'].map_store('hq').get_map('f1') and path.read_bytes()==before
    assert e['jobs'].get(j.job_id).status==JobStatus.PENDING


def test_delete_requires_admin(case,tmp_path,monkeypatch):
    e=case;auth=AuthStore(tmp_path/'auth-check');key=auth.create('operator','operator')
    monkeypatch.setattr(app.state,'auth',auth)
    monkeypatch.setattr(app.state,'settings',dataclasses.replace(app.state.settings,auth=True))
    r=e['client'].request('DELETE',URL,headers={'Authorization':'Bearer '+key},json={'name':'f1','preview_token':'x'})
    assert r.status_code==403 and e['registry'].map_store('hq').get_map('f1')


def test_location_preview_and_preset_status_without_changing_stored_format(case):
    e=case;p=preset(e)
    d=e['client'].get('/api/v1/sites/hq/locations/east/delete-preview').json()
    assert d['presets']==[{'preset_id':p['preset_id'],'name':p['name']}]
    assert e['client'].delete('/api/v1/sites/hq/locations/east').status_code==200
    assert e['client'].get('/api/v1/sites/hq/presets').json()[0]['missing_locations']==['east']
    stored=e['state'].presets.get('hq',p['preset_id'])
    assert 'status' not in stored and 'missing_locations' not in stored


def test_trash_cleanup_keeps_recent_and_incomplete_entries(tmp_path):
    root=tmp_path/'trash';root.mkdir()
    for name,deleted,complete in [('old',0,True),('recent',100,True),('incomplete',0,False)]:
        path=root/name;path.mkdir();(path/'deletion.json').write_text(json.dumps({'deleted_at':deleted,'complete':complete}))
    MapTrash(tmp_path,clock=lambda:RETENTION_SECONDS+1).tick()
    assert not (root/'old').exists() and (root/'recent').is_dir() and (root/'incomplete').is_dir()
