"""#2: 경고 있는 버전은 저장만 하고 명시적 확인 전에는 활성 맵을 보존한다."""
import io
import json

import pytest
from PIL import Image

from fms_server.main import app
from fms_server.tests.test_sites_api import client  # noqa: F401

BASE='/api/v1/sites/hq/maps'


def payload(width=20,height=20,resolution=.1,origin_x=0,black=False,mark=False):
    png=io.BytesIO();image=Image.new('L',(width,height),0 if black else 255)
    if mark:image.putpixel((0,0),0)
    image.save(png,format='PNG')
    return {'fms_map.json':json.dumps(dict(name='tiny',image='grid.png',resolution=resolution,
        origin_x=origin_x,origin_y=0,width_px=width,height_px=height)).encode(),'grid.png':png.getvalue()}


def setup_map(with_location=True):
    registry=app.state.sites;registry.create_site('hq','본사')
    store=registry.map_store('hq');old=store.ingest_upload('m',payload(),activate=True).version
    if with_location:registry.location_store('hq').create('끝점','m',1.5,.5)
    return store,old


def upload(client,**kw):
    force=kw.pop('force',False)
    return client.post(BASE,data={'map_id':'m','activate':'true','force':str(force).lower()},
        files=[('files',(name,data,'application/octet-stream')) for name,data in payload(**kw).items()])


def test_upload_warns_and_preserves_active_version_without_notifying(client,monkeypatch):
    store,old=setup_map();sent=[]
    monkeypatch.setattr(app.state.coordinator,'notify_map_activated',lambda *args:sent.append(args))
    r=upload(client,width=10);assert r.status_code==200,r.text
    d=r.json();assert d['requires_confirmation'] and not d['activated']
    assert d['activation_base_version']==old and d['notified_robots']==[] and sent==[]
    assert store.active_version('m')==old and store.resolve_version('m',d['version'])==d['version']
    assert any('끝점' in w and '범위 밖' in w for w in d['warnings'])


@pytest.mark.parametrize('change',[{'resolution':.2},{'origin_x':.5}])
def test_coordinate_system_change_always_requires_confirmation(client,change):
    store,old=setup_map(False)
    d=upload(client,**change).json()
    assert d['requires_confirmation'] and store.active_version('m')==old
    assert any('좌표를 다시 확인' in w for w in d['warnings'])


def test_occupied_destination_is_checked_against_candidate_not_current_map(client):
    store,old=setup_map()
    d=upload(client,black=True).json()
    assert d['requires_confirmation'] and store.active_version('m')==old
    assert any('끝점' in w and '주행 불가' in w for w in d['warnings'])


def test_explicit_activation_warns_then_force_confirms(client):
    store,old=setup_map()
    version=store.ingest_upload('m',payload(width=10)).version
    url=BASE+'/m/activate'
    first=client.post(url,json={'version':version})
    assert first.status_code==409 and first.json()['detail']['requires_confirmation']
    assert store.active_version('m')==old
    done=client.post(url,json={'version':version,'force':True,'base_version':old})
    assert done.status_code==200 and done.json()['warnings']
    assert store.active_version('m')==version


def test_confirmation_cannot_overwrite_a_newer_activation(client):
    store,old=setup_map()
    candidate=store.ingest_upload('m',payload(width=10)).version
    other=store.ingest_upload('m',payload(width=15)).version
    store.activate('m',other)
    r=client.post(BASE+'/m/activate',json={'version':candidate,'force':True,'base_version':old})
    assert r.status_code==409 and store.active_version('m')==other


def test_safe_candidate_keeps_existing_auto_activation(client):
    store,old=setup_map()
    d=upload(client,mark=True).json()
    assert d['activated'] and not d['requires_confirmation']
    assert store.active_version('m')==d['version']!=old


def test_upload_force_is_an_explicit_activation_confirmation(client):
    store,_=setup_map()
    d=upload(client,width=10,force=True).json()
    assert d['activated'] and not d['requires_confirmation'] and d['warnings']
    assert store.active_version('m')==d['version']
