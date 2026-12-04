"""FR-S-07: 실제 앱의 연속 허가·진행 증거·발행 횟수·부분 해제·복원 시험."""
import time

import pytest

from common.schemas import Order
from fms_server.task import JobStatus
from fms_server.tests.test_traffic import env  # noqa: F401
from fms_server.tests.test_reservation_strategy import BASE, enable, dispatch, finish, advance_clock


def latest(job):
    return Order.model_validate(job.order_snapshot)


def through(order):
    return next((n.sequence_id-1 for n in order.nodes if not n.released),len(order.nodes)-1)


def report(e,job,index,*,position=None,order=None):
    order = order or latest(job)
    p = position or (order.nodes[index].position.x,order.nodes[index].position.y)
    e['report'](job.robot_id,*p,order=order,node=index)


@pytest.mark.parametrize('lookahead',[2,3])
def test_initial_window_expands_only_with_progress_and_does_not_republish_duplicates(env,lookahead):
    e = env
    enable(e,lookahead)
    job,first = dispatch(e)
    assert through(first)==lookahead-1
    previous=first
    for index in range(len(first.nodes)):
        count=len(e['mqtt'].orders)
        report(e,job,index)
        current=latest(job)
        expected=min(index+lookahead,len(first.nodes)-1)
        assert through(current)==expected
        assert all(not n.released or current.nodes[i].released for i,n in enumerate(previous.nodes))
        assert len(e['mqtt'].orders)-count == int(through(current)>through(previous))
        if through(current)>through(previous):
            assert current.order_update_id==previous.order_update_id+1
        else:
            assert current.order_update_id==previous.order_update_id
        count=len(e['mqtt'].orders)
        for _ in range(3):
            report(e,job,index)
        assert len(e['mqtt'].orders)==count
        previous=current
    e['report']('R1',first.nodes[-1].position.x,first.nodes[-1].position.y)
    assert job.status==JobStatus.SUCCESS and job.done_commands==1


def test_passed_resources_are_freed_during_work_but_corridor_waits_for_body_clearance(env):
    e=env
    enable(e)
    job,_=dispatch(e)
    table=e['coord'].traffic.reservations.table
    plan=table.plans()[0]
    corridor={i for i,s in enumerate(plan.slots) if s.group_id}
    assert corridor and corridor<=plan.held_indices
    report(e,job,0)
    report(e,job,1)
    plan=table.plans()[0]
    assert job.status==JobStatus.WORKING and plan.cleared_slots
    assert corridor<=plan.held_indices
    # 분기점 바깥 연결선 r→b도 함께 보유한다. r 통과만으로는 이탈 증거가 아니다.
    report(e,job,3)
    report(e,job,3,position=(13,4.5))
    assert corridor<=table.plans()[0].held_indices
    report(e,job,3,position=(13,4.2))
    assert corridor<=table.plans()[0].held_indices
    report(e,job,4)
    assert corridor<=table.plans()[0].held_indices
    report(e,job,4,position=(13.8,3))
    plan=table.plans()[0]
    assert corridor<=set(plan.cleared_slots) and not corridor & plan.held_indices
    assert job.status==JobStatus.WORKING
    items=e['client'].get(BASE+'/traffic/reservations').json()['items']
    assert all(row['slot_index'] not in plan.cleared_slots for row in items)


@pytest.mark.parametrize('invalid',['old_timestamp','wrong_node','unreleased_jump','wrong_version','old_ack'])
def test_invalid_progress_cannot_expand_or_free_permissions(env,invalid):
    e=env
    enable(e)
    job,order=dispatch(e)
    before=e['coord'].traffic.reservations.table.plans()[0]
    count=len(e['mqtt'].orders)
    changes={}
    index=0
    if invalid=='old_timestamp':
        changes['timestamp']=before.requested_at-100
    elif invalid=='wrong_node':
        changes['last_node_id']='another-order-node'
    elif invalid=='unreleased_jump':
        index=len(order.nodes)-1
    elif invalid=='wrong_version':
        changes['map_version']='old-map'
    elif invalid=='old_ack':
        changes['order_update_id']=0
    state=e['fleet'].get('R1').state.model_copy(update={
        'order_id':order.order_id,'order_update_id':order.order_update_id,
        'last_node_id':order.nodes[index].node_id,'last_node_sequence_id':index,
        'timestamp':time.time(),**changes})
    e['fleet'].apply_state(state)
    after=e['coord'].traffic.reservations.table.plans()[0]
    assert after.grant_end==before.grant_end and after.held_indices==before.held_indices
    assert after.cleared_slots==before.cleared_slots and len(e['mqtt'].orders)==count


def test_restart_keeps_prefix_and_partial_release_and_new_report_resumes_expansion(env):
    from fms_server.traffic import TrafficController
    e=env
    enable(e)
    job,_=dispatch(e)
    report(e,job,0)
    before=latest(job)
    plan_before=e['coord'].traffic.reservations.table.plans()[0]
    count=len(e['mqtt'].orders)
    e['coord']._traffic=TrafficController(e['registry'],e['fleet'],e['jobs'])
    e['coord'].tick_traffic()
    after=latest(job)
    assert after.model_dump()==before.model_dump() and len(e['mqtt'].orders)==count
    restored=e['coord'].traffic.reservations.table.plans()[0]
    assert restored.held_indices==plan_before.held_indices and restored.cleared_slots==plan_before.cleared_slots
    report(e,job,1)
    assert through(latest(job))==4 and len(e['mqtt'].orders)==count+1


def test_uncertain_extension_is_retained_without_unchanged_republication(env,monkeypatch):
    e=env
    enable(e)
    job,initial=dispatch(e)
    attempts=[]
    def failed(order):
        attempts.append(order.model_dump())
        raise OSError('확장 발행 확인 불가')
    monkeypatch.setattr(e['mqtt'],'publish_order',failed)
    report(e,job,0)
    assert job.error and len(attempts)==1
    assert through(latest(job))==3
    plan=e['coord'].traffic.reservations.table.plans()[0]
    assert plan.grant_end==3 and plan.held_indices
    for _ in range(4):
        report(e,job,0,order=initial)
    assert len(attempts)==1 and through(latest(job))==3


def test_canceling_order_does_not_receive_new_prefix(env):
    e=env
    enable(e)
    job,initial=dispatch(e)
    e['coord'].cancel(job.job_id)
    count=len(e['mqtt'].orders)
    report(e,job,0)
    assert len(e['mqtt'].orders)==count
    assert through(latest(job))==through(initial)
    assert e['coord'].traffic.reservations.table.plans()
    e['report']('R1',3,5)
    assert job.status==JobStatus.CANCELED and not e['coord'].traffic.reservations.table.plans()


def test_lookahead_validation_and_original_command_mapping(env):
    e=env
    enable(e,2)
    for value in (0,6,True):
        assert e['client'].put(BASE+'/traffic',json={'lookahead_nodes':value}).status_code==422
    job=e['jobs'].create('hq',[{'type':'move','target':'east'},{'type':'wait','duration':2},
                              {'type':'move','target':'west'}],'R1')
    e['coord'].dispatch(job.job_id,'R1')
    order=latest(job)
    assert through(order)==1 and len(job.traffic['sources'])==3
    waits=[n for n in order.nodes if n.action]
    assert len(waits)==1 and waits[0].action.duration==2
    plan=e['coord'].traffic.reservations.table.plans()[0]
    assert plan.lookahead_nodes==2 and all(s.entry_seq is not None and s.exit_seq is not None for s in plan.slots)
    assert any(s.kind=='NODE' and s.entry_seq<waits[0].sequence_id<=s.exit_seq for s in plan.slots)
    assert e['client'].put(BASE+'/traffic',json={'lookahead_nodes':3}).status_code==409


def test_partial_corridor_marking_cannot_let_peer_wait_on_exit_junction(env,monkeypatch):
    e=env
    enable(e)
    graph=e['client'].get(BASE+'/roadmap').json()
    graph['nodes'].extend([{'node_id':'u','x':7,'y':5},{'node_id':'v','x':9,'y':5}])
    graph['edges']=[edge for edge in graph['edges'] if edge['edge_id']!='xy']
    graph['edges'].extend({'edge_id':a+b,'from_node':a,'to_node':b,'length':2,'width':1.5,
                           'single_occupancy':(a,b)==('u','v')}
                          for a,b in [('x','u'),('u','v'),('v','y')])
    response=e['client'].put(BASE+'/roadmap',json=graph)
    assert response.status_code==200,response.text
    first,_=dispatch(e)
    second,_=dispatch(e,'R2','west')
    advance_clock(e,monkeypatch)
    e['coord'].tick_traffic()
    assert through(latest(second))==-1  # 상대가 출구 분기점 r까지 접근하는 것을 먼저 막는다.
    plan=e['coord'].traffic.reservations.table.plans()[0]
    assert {'al','rb'}<={s.resource for s in plan.slots if s.group_id}
    finish(e,first)
    finish(e,second)
    assert first.status==second.status==JobStatus.SUCCESS


def test_unchanged_partial_resource_wait_keeps_one_event_segment(env,monkeypatch):
    e=env
    enable(e)
    graph=e['client'].get(BASE+'/roadmap').json()
    graph['nodes'].extend([{'node_id':'u','x':13,'y':6.75},{'node_id':'v','x':13,'y':6.5}])
    graph['edges']=[edge for edge in graph['edges'] if edge['edge_id']!='cr']
    graph['edges'].extend({'edge_id':a+b,'from_node':a,'to_node':b,'length':length,'width':1.5}
                          for a,b,length in [('c','u',.25),('u','v',.25),('v','r',1.5)])
    response=e['client'].put(BASE+'/roadmap',json=graph)
    assert response.status_code==200,response.text
    dispatch(e)
    waiting,_=dispatch(e,'R2','west')
    events=[]
    traffic=e['coord'].traffic
    monkeypatch.setattr(traffic,'_wait_event',lambda kind,*args,**kwargs:events.append(kind))
    advance_clock(e,monkeypatch)
    e['coord'].tick_traffic()
    assert through(latest(waiting))==0
    assert waiting.traffic['waiting']=='예약 자원 확보 대기'
    segment=waiting.traffic['wait_seg'].copy()
    count=len(events)
    for _ in range(8):
        e['coord'].tick_traffic()
    assert len(events)==count
    assert waiting.traffic['wait_seg']==segment
