"""#4: 한글 식별자 번들·표시 이름 다운로드와 SET_MAP URL 계약."""
import io
import json
import zipfile
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urlsplit

import pytest
from PIL import Image

from fms_server.coordinator import SiteCoordinator
from fms_server.fleet import Fleet
from fms_server.main import app
from fms_server.sites import SiteRegistry
from fms_server.tests.test_sites_api import client  # noqa: F401


def files():
    png=io.BytesIO();Image.new('L',(20,20),255).save(png,format='PNG')
    return {'fms_map.json':json.dumps(dict(name='tiny',image='grid.png',resolution=.1,
        origin_x=0,origin_y=0,width_px=20,height_px=20)).encode(), 'grid.png':png.getvalue()}


@pytest.mark.parametrize('site,mid',[('한글현장','floor-1'),('hq','한글맵')])
def test_unicode_bundle_header_and_zip(client,site,mid):
    registry=app.state.sites;registry.create_site(site,site)
    result=registry.map_store(site).ingest_upload(mid,files(),activate=True)
    response=client.get(f'/api/v1/sites/{quote(site,safe="")}/maps/{quote(mid,safe="")}/bundle')
    assert response.status_code==200
    header=response.headers['content-disposition']
    assert header.isascii() and "filename*=UTF-8''" in header
    assert unquote(header.split("filename*=UTF-8''",1)[1])==f'{site}-{mid}-{result.version}.zip'
    assert 'manifest.json' in zipfile.ZipFile(io.BytesIO(response.content)).namelist()


def test_export_filename_round_trips_without_header_injection(client):
    registry=app.state.sites;registry.create_site('hq','본사')
    registry.map_store('hq').ingest_upload('m',files(),name='창고 "A" #1',activate=True)
    response=client.get('/api/v1/sites/hq/maps/m/export')
    assert response.status_code==200
    header=response.headers['content-disposition']
    assert header.isascii() and '\r' not in header and '\n' not in header
    assert unquote(header.split("filename*=UTF-8''",1)[1]).startswith('창고 "A" #1-')


def test_set_map_url_encodes_path_and_token(tmp_path):
    registry=SiteRegistry(tmp_path);registry.create_site('현장 #1','본사')
    registry.map_store('현장 #1').ingest_upload('옛 맵',files(),activate=True)
    registry.register_robot('현장 #1','R-unicode','옛 맵')
    sent=[]
    coord=SiteCoordinator(Fleet(),registry,SimpleNamespace(publish_instant=sent.append),
        'http://localhost:8000',robot_token='token&plus+value')
    assert coord.notify_robot('R-unicode')
    url=sent[-1].params['url'];parts=urlsplit(url)
    assert url.isascii() and ' ' not in url
    assert parts.path==f'/api/v1/sites/{quote("현장 #1",safe="")}/maps/{quote("옛 맵",safe="")}/bundle'
    assert parse_qs(parts.query)['token']==['token&plus+value']
    assert sent[-1].params['map_id']=='옛 맵'
