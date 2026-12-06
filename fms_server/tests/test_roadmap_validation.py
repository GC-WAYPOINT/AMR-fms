from fms_server.tests.test_roadmap_api import env  # noqa


def test_validation_is_read_only_and_reports_disconnected_geometry(env):
    client,version,_=env
    url='/api/v1/sites/s/maps/m/roadmap'
    graph=client.post(url+'/generate',json={'map_version':version}).json()
    result=client.post(url+'/validate?legacy=1',json=graph)
    assert result.status_code==200 and result.json()['valid']
    assert client.get(url).status_code==404
    graph['edges']=[]
    result=client.post(url+'/validate?legacy=1',json=graph)
    assert not result.json()['valid'] and len(result.json()['components'])>1
    assert client.get(url).status_code==404
    graph['map_version']='old'
    assert client.post(url+'/validate?legacy=1',json=graph).status_code==409
