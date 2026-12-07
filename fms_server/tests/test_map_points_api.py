"""실시간 맵의 목적지/도킹 스테이션 등록 → 영속화·번들·도킹 작업 연결 검증."""
import io
import json
import math
import zipfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from common.schemas import Pose
from fms_server.locations import LocationStore
from fms_server.main import app
from fms_server.mapkit.chargers import require_charger
from fms_server.sites import SiteRegistry

BASE='/api/v1/sites/hq/maps/f1'


@pytest.fixture
def env(tmp_path, monkeypatch):
    with TestClient(app) as client:
        app.state.allocator.stop()
        registry=SiteRegistry(tmp_path);registry.create_site('hq','현장')
        app.state.sites=registry
        app.state.coordinator._registry=registry;app.state.broadcaster._registry=registry
        image=io.BytesIO();Image.new('L',(60,40),255).save(image,format='PNG')
        files={'fms_map.json':json.dumps(dict(name='test',image='grid.png',resolution=.1,
                origin_x=-1,origin_y=-2,width_px=60,height_px=40)).encode(),
               'grid.png':image.getvalue(),
               'zone_meta.json':json.dumps({'zones':[{'id':'z1','name':'금지','type':'prohibit',
                                  'polygon':[[0,0],[1,0],[1,1],[0,1]]}]}).encode()}
        store=registry.map_store('hq');result=store.ingest_upload('f1',files,activate=True)
        notifications=[]
        monkeypatch.setattr(app.state.coordinator,'notify_map_activated',lambda site,map_id:notifications.append((site,map_id)) or ['AMR-001'])
        yield client,registry,store,result.version,notifications


def payload(version,**values):
    return dict(base_version=version,name='지점-A',x=2,y=1,theta=0)|values


def test_map_location_registration_keeps_version(env):
    client,registry,store,version,notifications=env
    r=client.post(BASE+'/locations',json=payload(version,type='parking',theta=math.pi/2))
    assert r.status_code==200,r.text
    loc=registry.location_store('hq').get('지점-A')
    assert loc.map_id=='f1' and loc.type=='parking'
    assert loc.theta==math.pi/2 and loc.x==2
    assert store.active_version('f1')==version
    assert notifications==[]
    assert len(store.get_map('f1').versions)==1


def test_docking_station_creates_destination_and_physical_charger(env):
    client,registry,store,version,notifications=env
    before=store.load_map_model('f1').classify_grid().copy()
    r=client.post(BASE+'/docking-stations',json=payload(version,name='충전-A',entry='BACKWARD',theta=-math.pi/2))
    assert r.status_code==200,r.text
    active=r.json()['version']
    assert active!=version and store.active_version('f1')==active
    assert r.json()['notified_robots']==['AMR-001']
    loc=registry.location_store('hq').get('충전-A')
    assert loc.type=='charger'
    require_charger(store,'f1',Pose(x=2,y=1,theta=-math.pi/2),'BACKWARD')
    assert np.array_equal(before,store.load_map_model('f1').classify_grid())
    assert store.load_annotations('f1').zones[0].zone_id=='z1'
    bundle=zipfile.ZipFile(io.BytesIO(store.bundle_zip('f1')))
    chargers=json.loads(bundle.read('chargers.json'))['chargers']
    assert chargers[0]['id']=='충전-A' and chargers[0]['entry']=='BACKWARD'
    assert 'chargers.json' not in zipfile.ZipFile(io.BytesIO(store.bundle_zip('f1',version))).namelist()
    assert store.verify_integrity('f1')==[]
    assert notifications==[('hq','f1')]


def test_docking_station_update_moves_charger_and_destination(env):
    client,registry,store,version,notifications=env
    created=client.post(BASE+'/docking-stations',json=payload(version,name='충전-A',entry='BACKWARD',theta=-math.pi/2))
    assert created.status_code==200,created.text
    v1=created.json()['version']
    got=client.get(BASE+'/docking-stations/충전-A');assert got.status_code==200
    assert got.json()['entry']=='BACKWARD' and got.json()['x']==2
    r=client.put(BASE+'/docking-stations/충전-A',json=dict(base_version=v1,x=3,y=0,theta=math.pi/2))
    assert r.status_code==200,r.text
    v2=r.json()['version'];assert v2!=v1 and store.active_version('f1')==v2
    loc=registry.location_store('hq').get('충전-A')
    assert (loc.x,loc.y,loc.theta)==(3,0,math.pi/2) and loc.type=='charger'
    require_charger(store,'f1',Pose(x=3,y=0,theta=math.pi/2),'BACKWARD')      # entry 는 그대로
    assert store.verify_integrity('f1')==[]
    r=client.put(BASE+'/docking-stations/충전-A',json=dict(base_version=v2,x=3,y=0,theta=math.pi/2,entry='FORWARD'))
    assert r.status_code==200 and store.charger_entry('f1','충전-A').entry=='FORWARD'


def test_docking_station_update_rejects_stale_missing_and_out_of_bounds(env):
    client,registry,store,version,_=env
    v1=client.post(BASE+'/docking-stations',json=payload(version,name='충전-A')).json()['version']
    assert client.put(BASE+'/docking-stations/충전-A',json=dict(base_version=version,x=3,y=0)).status_code==409
    assert client.put(BASE+'/docking-stations/없음',json=dict(base_version=v1,x=3,y=0)).status_code==404
    assert client.put(BASE+'/docking-stations/충전-A',json=dict(base_version=v1,x=99,y=0)).status_code==422
    assert store.active_version('f1')==v1 and registry.location_store('hq').get('충전-A').x==2
    registry.location_store('hq').create('작업','f1',2,1)
    assert client.put(BASE+'/docking-stations/작업',json=dict(base_version=v1,x=3,y=0)).status_code==422   # 충전소가 아님


def test_docking_station_owns_its_approach_node_and_no_waypoint_is_placed(env):
    client,registry,store,version,_=env
    locations=registry.location_store('hq')
    r=client.post(BASE+'/docking-stations',json=payload(version,name='충전-A',entry='FORWARD',theta=0))
    assert r.status_code==200,r.text
    # FORWARD 진입은 충전기 뒤쪽(방향 반대) 0.6 m, 방향은 같다. 기본 위치라 custom 이 아니다
    ap=r.json()['approach']
    assert (round(ap['x'],3),round(ap['y'],3),ap['theta'],ap['custom'])==(1.4,1,0,False)
    assert [l.name for l in locations.list()]==['충전-A']                     # 진입 노드는 목적지(경유점)로 만들지 않는다
    v1=r.json()['version']
    # 충전기만 옮기면 기본 위치가 따라간다 (BACKWARD 는 앞쪽 0.6 m)
    r=client.put(BASE+'/docking-stations/충전-A',json=dict(base_version=v1,x=3,y=0,theta=math.pi/2,entry='BACKWARD'))
    assert r.status_code==200,r.text
    ap=r.json()['approach']
    assert (round(ap['x'],3),round(ap['y'],3),round(ap['theta'],3))==(3,0.6,round(math.pi/2,3))
    # 진입 노드를 직접 옮기면 그 자리에 남고, 충전기를 옮겨도 따라가지 않는다
    v2=r.json()['version']
    r=client.put(BASE+'/docking-stations/충전-A',json=dict(base_version=v2,x=3,y=0,theta=0,approach_x=2.5,approach_y=1.5))
    assert r.status_code==200,r.text
    assert r.json()['approach']['custom'] and (r.json()['approach']['x'],r.json()['approach']['y'])==(2.5,1.5)
    r=client.put(BASE+'/docking-stations/충전-A',json=dict(base_version=r.json()['version'],x=3.2,y=0,theta=0))
    assert (r.json()['approach']['x'],r.json()['approach']['y'])==(2.5,1.5)
    # 기본 위치로 되돌리기
    r=client.put(BASE+'/docking-stations/충전-A',json=dict(base_version=r.json()['version'],x=3.2,y=0,theta=0,reset_approach=True))
    assert not r.json()['approach']['custom']
    listed=client.get(BASE+'/docking-stations').json()
    assert [d['name'] for d in listed]==['충전-A'] and round(listed[0]['approach']['x'],3)==3.8   # 진입 방향 BACKWARD 는 앞쪽


def test_approach_node_must_be_inside_the_map_and_come_with_both_coordinates(env):
    client,registry,store,version,_=env
    assert client.post(BASE+'/docking-stations',json=payload(version,name='충전-A',approach_x=1)).status_code==422
    assert client.post(BASE+'/docking-stations',json=payload(version,name='충전-A',approach_x=99,approach_y=0)).status_code==422
    assert registry.location_store('hq').list()==[] and store.active_version('f1')==version


def test_deleting_docking_station_removes_charger_destination_and_legacy_approach_only(env):
    client,registry,store,version,_=env
    locations=registry.location_store('hq')
    r=client.post(BASE+'/docking-stations',json=payload(version,name='충전-A'))
    locations.create('충전-A 진입','f1',0,0,0,'waypoint')                       # 예전 방식이 만든 진입 경유점
    locations.create('직접 만든 진입','f1',0,0,0,'waypoint')
    r=client.delete(BASE+'/docking-stations/충전-A',params={'base_version':r.json()['version']})
    assert r.status_code==200,r.text
    assert {l.name for l in locations.list()}=={'직접 만든 진입'}
    assert store.charger_entry('f1','충전-A') is None and store.list_chargers('f1')==[]
    assert client.delete(BASE+'/docking-stations/충전-A',params={'base_version':r.json()['version']}).status_code==404


def test_docking_job_gets_a_move_to_the_charger_approach_node_first(env):
    client,registry,store,version,_=env
    client.post(BASE+'/docking-stations',json=payload(version,name='충전-A'))
    registry.location_store('hq').create('일반 충전','f1',0,0,0,'charger')            # chargers.json 에 없는 충전소는 그대로
    jobs=app.state.jobs
    dock=lambda target:[{'type':'docking','target':target,'params':{'entry':'FORWARD','undock_distance':.6,'min_charge':80}}]
    job=jobs.create('hq',dock('충전-A'),'AMR-001')
    assert [(c.kind,c.target) for c in job.commands]==[('move','충전-A'),('docking','충전-A')]
    again=jobs.create('hq',[{'type':'move','target':'충전-A'},*dock('충전-A')],'AMR-001')
    assert len(again.commands)==2                                                      # 이미 앞에 있으면 더 넣지 않는다
    steps=[{'map_id':'f1','pose':{'x':2,'y':1,'theta':0}}]
    with_steps=jobs.create('hq',dock('충전-A'),'AMR-001',resolved_steps=steps)
    assert len(with_steps.resolved_steps)==2 and round(with_steps.resolved_steps[0]['pose']['x'],3)==1.4
    assert [c.kind for c in jobs.create('hq',dock('일반 충전'),'AMR-001').commands]==['docking']


@pytest.mark.parametrize('change',[
    {'x':10},{'y':-3},{'theta':4},{'name':''},{'entry':'SIDEWAYS'},
])
def test_invalid_station_leaves_no_destination_or_active_version_change(env,change):
    client,registry,store,version,notifications=env
    r=client.post(BASE+'/docking-stations',json=payload(version,**change))
    assert r.status_code==422,r.text
    assert registry.location_store('hq').list()==[]
    assert store.active_version('f1')==version
    assert len(store.get_map('f1').versions)==1
    assert notifications==[]


def test_stale_map_and_duplicate_name_do_not_partially_register(env):
    client,registry,store,version,_=env
    registry.location_store('hq').create('이미 있음','f1',2,1)
    r=client.post(BASE+'/docking-stations',json=payload(version,name='이미 있음'))
    assert r.status_code==422
    r=client.post(BASE+'/locations',json=payload('stale'))
    assert r.status_code==409
    assert store.active_version('f1')==version
    assert len(registry.location_store('hq').list())==1


def test_location_save_failure_does_not_activate_prepared_charger_map(env,monkeypatch):
    client,registry,store,version,notifications=env
    def failed(*args):raise OSError('테스트 저장 실패')
    monkeypatch.setattr(LocationStore,'_save',failed)
    with pytest.raises(OSError):
        client.post(BASE+'/docking-stations',json=payload(version))
    assert store.active_version('f1')==version
    assert registry.location_store('hq').list()==[]
    assert notifications==[]


def test_shared_location_lock_preserves_concurrent_registrations(env):
    _,registry,_,_,_=env
    def create(i):
        registry.location_store('hq').create(f'지점-{i}','f1',2,1)
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(create,range(8)))
    assert len(registry.location_store('hq').list())==8
