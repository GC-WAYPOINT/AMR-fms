"""FR-S-08: 새 실제 보고의 지연·일시정지·복원과 안전한 통행권 확장 회귀 시험."""
import json
from types import SimpleNamespace

import pytest

from common.schemas import BusySubState, NodeProgress, Order, RobotState
from fms_server.reservations import ReservationError
from fms_server.tests.factories import make_state
from fms_server.tests.test_traffic import env  # noqa: F401
from fms_server.tests.test_reservation_strategy import BASE, dispatch, enable as enable_roadmap


def enable(e):
    enable_roadmap(e)
    # 맵/그래프 준비가 오래 걸려도 배정 직전의 유효 State를 공급한다.
    # STALE 기준을 완화하거나 안전 검사를 우회하지 않는다.
    for rid in ('R1','R2','R3'):
        pose=e['fleet'].get(rid).state.pose
        e['report'](rid,pose.x,pose.y)


def latest(job):
    return Order.model_validate(job.order_snapshot)


def plan(e,job):
    return e['coord'].traffic.reservations._plan(job)


def delayed_report(e,job,monkeypatch,*,at=None,index=0,position=None,**changes):
    before=plan(e,job)
    at=at if at is not None else max(s.expected_exit for s in before.slots)+30.
    monkeypatch.setattr('fms_server.reservation_strategy.time',SimpleNamespace(time=lambda:at))
    order=latest(job)
    pose=order.nodes[index].position
    x,y=position or (pose.x,pose.y)
    state=make_state(job.robot_id,x=x,y=y,map_id=job.traffic['uid'],map_version=before.map_version,
                     state=RobotState.BUSY,order_id=order.order_id)
    e['fleet'].apply_state(state.model_copy(update={
        'timestamp':at,'traffic_control':True,'order_update_id':order.order_update_id,
        'last_node_id':order.nodes[index].node_id,'last_node_sequence_id':index,
        'sub_state':BusySubState.WAITING,**changes}))
    return at


def test_late_state_recalculates_remaining_windows_and_saves_without_revoking_prefix(env,monkeypatch):
    e=env
    enable(e)
    job,initial=dispatch(e)
    before=plan(e,job)
    delayed_report(e,job,monkeypatch)
    after=plan(e,job)
    assert after.reschedule_count==1 and after.rescheduled_at>before.start_at
    assert after.grant_end>=before.grant_end
    assert before.held_indices <= after.held_indices | set(after.cleared_slots)
    assert all(not n.released or latest(job).nodes[i].released for i,n in enumerate(initial.nodes))
    assert max(s.expected_exit for s in after.slots)>max(s.expected_exit for s in before.slots)
    stored=json.loads((e['tmp']/'sites/hq/jobs.json').read_text())['jobs'][job.job_id]['traffic']['reservation']
    assert stored==json.loads(json.dumps(after.snapshot()))
    items=e['client'].get(BASE+'/traffic/reservations',params={'horizon_s':3600}).json()['items']
    assert items and all(i['reschedule_count']==1 for i in items)


def test_paused_state_retimes_but_cannot_issue_new_permissions_and_resume_can(env,monkeypatch):
    e=env
    enable(e)
    job,initial=dispatch(e)
    count=len(e['mqtt'].orders)
    at=delayed_report(e,job,monkeypatch,paused=True)
    assert plan(e,job).reschedule_count==1
    assert latest(job).order_update_id==initial.order_update_id
    assert [n.released for n in latest(job).nodes]==[n.released for n in initial.nodes]
    assert len(e['mqtt'].orders)==count
    delayed_report(e,job,monkeypatch,at=at+.2,paused=False)
    assert latest(job).order_update_id==initial.order_update_id+1
    assert len(e['mqtt'].orders)==count+1


def test_repeated_or_old_report_does_not_retime_or_republish_again(env,monkeypatch):
    e=env
    enable(e)
    job,_=dispatch(e)
    at=delayed_report(e,job,monkeypatch)
    before=plan(e,job)
    sent=len(e['mqtt'].orders)
    for timestamp in (at,at-1.,at+.2):
        delayed_report(e,job,monkeypatch,at=timestamp)
    assert plan(e,job).reschedule_count==before.reschedule_count
    assert plan(e,job).slots==before.slots
    assert len(e['mqtt'].orders)==sent


@pytest.mark.parametrize('invalid',['map','order','ack','node','unreleased'])
def test_invalid_late_state_cannot_recalculate_or_extend(env,monkeypatch,invalid):
    e=env
    enable(e)
    job,order=dispatch(e)
    before=plan(e,job)
    at=max(s.exit for s in before.slots)+30
    changes={'timestamp':at,'order_id':order.order_id,'order_update_id':order.order_update_id,
             'last_node_id':order.nodes[0].node_id,'last_node_sequence_id':0}
    if invalid=='map': changes['map_version']='other'
    elif invalid=='order': changes['order_id']='other'
    elif invalid=='ack': changes['order_update_id']=0
    elif invalid=='node': changes['last_node_id']='other'
    else:
        changes['last_node_id']=order.nodes[-1].node_id
        changes['last_node_sequence_id']=len(order.nodes)-1
    monkeypatch.setattr('fms_server.reservation_strategy.time',SimpleNamespace(time=lambda:at))
    e['fleet'].apply_state(e['fleet'].get('R1').state.model_copy(update=changes))
    assert plan(e,job)==before


def test_waiting_peer_is_retimed_and_still_blocked_by_actual_usage(env,monkeypatch):
    e=env
    enable(e)
    first,_=dispatch(e)
    waiting,_=dispatch(e,'R2','west')
    before=plan(e,waiting)
    delayed_report(e,first,monkeypatch,paused=True)
    after=plan(e,waiting)
    assert after.start_at>before.start_at and after.reschedule_count==1
    assert not any(n.released for n in latest(waiting).nodes)
    assert waiting.traffic['reservation']['start_at']==after.start_at
    assert plan(e,first).held_indices


def test_failed_recalculation_keeps_permissions_and_blocks_extension_until_retry(env,monkeypatch):
    e=env
    enable(e)
    job,initial=dispatch(e)
    strategy=e['coord'].traffic.reservations
    original=strategy.table.delay
    attempts=[]
    def failure(*args,**kwargs):
        attempts.append(args)
        raise ReservationError('시간표 확인 필요')
    monkeypatch.setattr(strategy.table,'delay',failure)
    before=plan(e,job)
    at=delayed_report(e,job,monkeypatch)
    assert job.traffic['reschedule_error'] and plan(e,job).slots==before.slots
    assert latest(job).model_dump()==initial.model_dump()
    for timestamp in (at+.2,at+.6):
        delayed_report(e,job,monkeypatch,at=timestamp)
    assert len(attempts)==1
    monkeypatch.setattr(strategy.table,'delay',original)
    delayed_report(e,job,monkeypatch,at=at+1)
    assert 'reschedule_error' not in job.traffic
    assert plan(e,job).reschedule_count==1 and plan(e,job).grant_end>before.grant_end


def test_rescheduled_time_gate_keeps_existing_prefix_without_changing_order(env,monkeypatch):
    from dataclasses import replace
    e=env
    enable(e)
    job,initial=dispatch(e)
    strategy=e['coord'].traffic.reservations
    before=plan(e,job)
    strategy.table.restore(replace(before,grant_not_before=before.start_at+100))
    e['report']('R1',initial.nodes[0].position.x,initial.nodes[0].position.y,order=initial,node=0)
    assert latest(job).model_dump()==initial.model_dump()
    assert before.held_indices <= plan(e,job).held_indices | set(plan(e,job).cleared_slots)
    monkeypatch.setattr('fms_server.reservation_strategy.time',SimpleNamespace(time=lambda:before.start_at+101))
    e['coord'].tick_traffic()
    assert latest(job).order_update_id==initial.order_update_id+1


def test_expired_time_gate_with_invalid_latest_ack_or_node_cannot_extend(env,monkeypatch):
    from dataclasses import replace
    e=env
    enable(e)
    job,initial=dispatch(e)
    strategy=e['coord'].traffic.reservations
    before=plan(e,job)
    strategy.table.restore(replace(before,grant_not_before=before.start_at+100))
    e['report']('R1',initial.nodes[0].position.x,initial.nodes[0].position.y,order=initial,node=0)
    state=e['fleet'].get('R1').state
    monkeypatch.setattr('fms_server.reservation_strategy.time',SimpleNamespace(time=lambda:before.start_at+101))
    for changes in ({'order_update_id':0},{'last_node_id':'wrong-node'}):
        e['fleet'].apply_state(state.model_copy(update={'timestamp':state.timestamp+.1,**changes}))
        assert latest(job).order_update_id==initial.order_update_id
        assert plan(e,job).grant_end==before.grant_end


def test_before_first_node_requires_matching_remaining_order_to_retime(env,monkeypatch):
    e=env
    enable(e)
    job,order=dispatch(e)
    before=plan(e,job)
    at=max(s.exit for s in before.slots)+30
    monkeypatch.setattr('fms_server.reservation_strategy.time',SimpleNamespace(time=lambda:at))
    state=e['fleet'].get('R1').state.model_copy(update={
        'timestamp':at,'order_id':order.order_id,'order_update_id':order.order_update_id,
        'last_node_id':'previous-order','node_states':[
            NodeProgress(node_id=n.node_id,sequence_id=n.sequence_id,released=n.released) for n in order.nodes]})
    e['fleet'].apply_state(state)
    after=plan(e,job)
    assert after.reschedule_count==1 and after.last_progress==-1
    assert after.grant_end==before.grant_end


def test_restart_restores_retimed_calendar_and_waits_for_new_state(env,monkeypatch):
    from fms_server.traffic import TrafficController
    e=env
    enable(e)
    job,_=dispatch(e)
    at=delayed_report(e,job,monkeypatch,paused=True)
    before=plan(e,job)
    count=len(e['mqtt'].orders)
    e['coord']._traffic=TrafficController(e['registry'],e['fleet'],e['jobs'])
    e['coord'].tick_traffic()
    assert plan(e,job)==before and len(e['mqtt'].orders)==count
    delayed_report(e,job,monkeypatch,at=at+.2,paused=False)
    assert plan(e,job).grant_end>before.grant_end


def test_mid_edge_delay_keeps_cleared_history_and_updates_progress_time_anchor(env,monkeypatch):
    e=env
    enable(e)
    job,_=dispatch(e)
    order=latest(job)
    a,b=order.nodes[0].position,order.nodes[1].position
    at=delayed_report(e,job,monkeypatch,position=((a.x+b.x)/2,(a.y+b.y)/2))
    before=plan(e,job)
    assert before.cleared_slots
    historical={i:before.slots[i] for i in before.cleared_slots}
    delayed_report(e,job,monkeypatch,at=at+3,position=((a.x+b.x)/2,(a.y+b.y)/2))
    after=plan(e,job)
    assert after.reschedule_count>before.reschedule_count
    assert after.progress_expected_at>before.progress_expected_at
    assert all(after.slots[i]==s for i,s in historical.items())


def test_inserted_zone_gate_without_graph_node_can_still_recalculate_a_pause(env,monkeypatch):
    from fms_server.tests.test_traffic import add_zone
    e=env
    add_zone(e)
    e['version']=e['registry'].map_store('hq').active_version('f1')
    enable(e)
    job,order=dispatch(e)
    before=plan(e,job)
    candidates=[n.sequence_id for n in order.nodes if n.released and not any(
        s.kind=='NODE' and s.entry_seq<=n.sequence_id<=s.exit_seq for s in before.slots)]
    assert candidates, '기존 zone gate가 삽입한 실제 오더 경계를 시험합니다.'
    delayed_report(e,job,monkeypatch,index=candidates[0],paused=True)
    after=plan(e,job)
    assert after.reschedule_count==1 and after.progress_expected_at>0
    assert after.grant_end==before.grant_end


def test_related_jobs_are_persisted_once_per_site_and_delay_updates_are_rate_limited(env,monkeypatch):
    e=env
    enable(e)
    first,order=dispatch(e)
    waiting,_=dispatch(e,'R2','west')
    e['report']('R1',order.nodes[0].position.x,order.nodes[0].position.y,order=order,node=0)
    writes=[]
    original=e['jobs'].save
    def save(job):
        writes.append(job.job_id)
        original(job)
    monkeypatch.setattr(e['jobs'],'save',save)
    at=delayed_report(e,first,monkeypatch,paused=True)
    assert len(writes)==1
    assert plan(e,first).reschedule_count==plan(e,waiting).reschedule_count==1
    before=plan(e,first)
    for timestamp in (at+.6,at+.8):
        delayed_report(e,first,monkeypatch,at=timestamp,paused=True)
    assert plan(e,first).slots==before.slots and len(writes)==1
    delayed_report(e,first,monkeypatch,at=at+1.1,paused=True)
    assert plan(e,first).reschedule_count==2 and len(writes)==2


def test_unreleased_waiting_order_cannot_retime_the_running_robot(env,monkeypatch):
    e=env
    enable(e)
    first,_=dispatch(e)
    waiting,order=dispatch(e,'R2','west')
    strategy=e['coord'].traffic.reservations
    before=strategy.table.plans()
    assert not plan(e,waiting).released
    at=max(s.exit for p in before for s in p.slots)+100
    monkeypatch.setattr('fms_server.reservation_strategy.time',SimpleNamespace(time=lambda:at))
    state=e['fleet'].get('R2').state.model_copy(update={
        'timestamp':at,'order_id':order.order_id,'order_update_id':order.order_update_id,
        'last_node_id':'previous-order','node_states':[
            NodeProgress(node_id=n.node_id,sequence_id=n.sequence_id,released=n.released) for n in order.nodes]})
    e['fleet'].apply_state(state)
    assert strategy.table.plans()==before
    assert not any(n.released for n in latest(waiting).nodes)


def test_previous_full_route_waiting_snapshot_accepts_propagated_calendar(env,monkeypatch):
    from dataclasses import replace
    e=env
    enable(e)
    first,order=dispatch(e)
    waiting,_=dispatch(e,'R2','west')
    strategy=e['coord'].traffic.reservations
    old=plan(e,waiting)
    legacy=replace(old,lookahead_nodes=0,slots=tuple(replace(s,entry_seq=None,exit_seq=None) for s in old.slots))
    strategy.table.restore(legacy)
    waiting.traffic['reservation']=legacy.snapshot()
    e['jobs'].save(waiting)
    delayed_report(e,first,monkeypatch,paused=True)
    after=plan(e,waiting)
    stored=json.loads((e['tmp']/'sites/hq/jobs.json').read_text())['jobs']
    assert after.start_at>legacy.start_at
    assert stored[waiting.job_id]['traffic']['reservation']['start_at']==after.start_at
    assert not any(n.released for n in latest(waiting).nodes)
