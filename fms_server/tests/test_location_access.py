import pytest
from common.schemas import Order
from fms_server.task import JobError
from fms_server.locations import LocationError
from fms_server.tests.test_traffic import env  # noqa


def test_waiting_location_reference_and_capacity(env):
    e=env;store=e['registry'].location_store('hq')
    store.create('waiting','f1',4,5,type='parking')
    loc=store.configure_approach('east','waiting')
    assert loc.max_approaching==2 and store.get('east').waiting_location=='waiting'
    with pytest.raises(LocationError):store.delete('waiting')
    with pytest.raises(LocationError):store.configure_approach('east','east')
    store.update('waiting',new_name='renamed')
    assert store.get('east').waiting_location=='renamed'
    e['report']('R1',3,3);e['report']('R2',13,7);e['report']('R3',3,1)
    for rid in ('R1','R2'):
        job=e['jobs'].create('hq',[dict(type='move',target='east')],rid)
        e['coord'].dispatch(job.job_id)
    third=e['jobs'].create('hq',[dict(type='move',target='east')],'R3')
    with pytest.raises(JobError,match='접근 상한'):e['coord'].dispatch(third.job_id)


def test_occupied_destination_limits_permit_to_waiting_node(env):
    e=env;store=e['registry'].location_store('hq')
    store.create('waiting','f1',4,5,type='parking');store.configure_approach('east','waiting')
    e['report']('R2',13,3)
    job=e['jobs'].create('hq',[dict(type='move',target='east')],'R1');e['coord'].dispatch(job.job_id)
    order=Order.model_validate(job.order_snapshot)
    assert len(order.nodes)==2 and [n.released for n in order.nodes]==[True,False]
    assert list(job.traffic['sources'].values())==[0]
    assert '대기 지점' in job.traffic['waiting']
    e['report']('R2',14,7);e['coord'].tick_traffic()
    assert all(n['released'] for n in job.order_snapshot['nodes'])


def test_legacy_api_uses_main_fields_and_migrates_only_configured_limits(env):
    from fms_server.locations import NamedLocation
    e=env;store=e['registry'].location_store('hq')
    store.create('waiting','f1',4,5,type='parking')
    url='/api/v1/sites/hq/locations/east'
    response=e['client'].put(url+'/approach',json={'waiting_location':'waiting','max_approaching':3})
    assert response.status_code==200,response.text
    assert response.json()['wait_point']=='waiting' and response.json()['max_inbound']==3
    raw=store.get('east').to_dict()
    assert 'waiting_location' not in raw and 'max_approaching' not in raw
    assert e['client'].put(url,json={'max_inbound':1}).json()['max_approaching']==1
    old={'map_id':'f1','x':3,'y':3,'waiting_location':None,'max_approaching':2}
    assert NamedLocation.from_dict('old',old).max_inbound is None
    old['waiting_location']='waiting'
    assert NamedLocation.from_dict('old',old).to_dict()['max_inbound']==2


@pytest.mark.parametrize('kind',['station','storage','buffer'])
def test_main_default_cap_applies_without_wait_point(env,kind):
    e=env;store=e['registry'].location_store('hq');store.create('work','f1',8,5,type=kind)
    e['coord'].allocation_strategy=lambda site:{'allocator':'GREEDY','default_max_inbound':2}
    for rid in ('R1','R2'):
        job=e['jobs'].create('hq',[dict(type='move',target='work')],rid);e['coord'].dispatch(job.job_id)
    third=e['jobs'].create('hq',[dict(type='move',target='work')],'R3')
    with pytest.raises(JobError,match='동시 접근 상한'):e['coord'].dispatch(third.job_id)


def test_main_wait_point_works_in_reservation_without_duplicate_zone_nodes(env):
    from fms_server.tests.test_reservation_strategy import enable
    e=env;enable(e)
    response=e['client'].put('/api/v1/sites/hq/locations/east',json={'wait_point':'west','max_inbound':2})
    assert response.status_code==200,response.text
    e['report']('R2',13,3)
    job=e['jobs'].create('hq',[dict(type='move',target='east')],'R1');e['coord'].dispatch(job.job_id)
    assert len(job.traffic['location_access'])==1 and not job.traffic.get('stations')
    assert list(job.traffic['sources'].values())==[0]
    target=job.traffic['location_access'][0]['target']
    assert not next(n['released'] for n in job.order_snapshot['nodes'] if n['node_id']==target)
