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
