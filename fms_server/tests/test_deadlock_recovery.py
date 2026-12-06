import time
from common.schemas import RobotState, PauseSource, Order
from fms_server.task import JobStatus, compile_to_order
from fms_server.tests.test_traffic import env  # noqa


def setup(e):
    e['mqtt'].connected=True
    jobs=[]
    for rid,priority in [('R1',0),('R2',5)]:
        j=e['jobs'].create('hq',[{'type':'move','target':'east'}],rid)
        j.status=JobStatus.WORKING;j.order_id=j.job_id;j.priority=priority
        order=compile_to_order(j,e['registry']);j.order_snapshot=order.model_dump(mode='json')
        j.traffic={'map':'hq/f1','map_id':'f1','uid':e['registry'].map_store('hq').map_uid('f1'),
                   'version':e['version'],'crossings':[],'sources':{},'waiting':'예약 자원 확보 대기'}
        e['jobs'].save(j)
        e['report'](rid,3 if rid=='R1' else 13,3 if rid=='R1' else 7,order=order)
        jobs.append(j)
    return jobs


def test_recovery_waits_for_stop_ack_then_escape_and_resumes_same_job(env,monkeypatch):
    e=env;a,b=setup(e);c=e['coord'];manager=c.deadlocks
    cycle={'deadlocks':[{'robots':['R1','R2']}],'stalls':[],'edges':[]}
    monkeypatch.setattr(manager,'route',lambda j,s:{'points':[{'x':3,'y':8,'theta':0}],'zones':[]})
    manager.tick(cycle,time.time())
    ctx=a.traffic['deadlock_recovery'];assert 'deadlock_recovery' not in b.traffic
    assert ctx['old_order']==a.job_id and manager.blocks('hq','f1')
    assert [i.action_type.value for i in e['mqtt'].instants][-2:]==['PAUSE','CANCEL_ORDER']
    state=e['fleet'].get('R1').state
    manager.on_state(a,state.model_copy(update={'order_id':None,'state':RobotState.IDLE,'timestamp':ctx['at']-1}))
    assert ctx['phase']=='cancel' and not e['mqtt'].orders
    peer=e['fleet'].get('R2').state
    e['fleet'].apply_state(peer.model_copy(update={'paused':True,'pause_source':PauseSource.FMS,'velocity':0,'timestamp':ctx['at']+.1}))
    stopped=state.model_copy(update={'order_id':None,'state':RobotState.IDLE,'velocity':0,'timestamp':ctx['at']+.2})
    e['fleet'].apply_state(stopped)
    assert ctx['phase']=='escape' and e['mqtt'].orders[-1].order_id==ctx['escape_order']
    e['fleet'].apply_state(stopped.model_copy(update={'order_id':ctx['escape_order'],'state':RobotState.BUSY,'timestamp':ctx['sent_at']+.1}))
    assert a.done_commands==0 and not a.status.terminal
    e['fleet'].apply_state(stopped.model_copy(update={'pose':stopped.pose.model_copy(update={'x':3,'y':8}),'timestamp':ctx['sent_at']+.2}))
    assert ctx['phase']=='resume'
    manager.tick({'deadlocks':[]},time.time())
    assert a.status==JobStatus.ASSIGNED and a.order_id==a.job_id+'-r1'
    assert a.done_commands==0 and not manager.blocks('hq','f1')
    assert e['mqtt'].instants[-1].action_type.value=='RESUME'


def test_no_safe_route_does_not_cancel_or_revoke(env,monkeypatch):
    e=env;setup(e);manager=e['coord'].deadlocks
    monkeypatch.setattr(manager,'route',lambda j,s:None)
    before=dict(e['coord'].traffic.data['leases'])
    manager.tick({'deadlocks':[{'robots':['R1','R2']}]},time.time())
    assert not manager.contexts() and not e['mqtt'].instants
    assert e['coord'].traffic.data['leases']==before


def test_coordinator_zone_handler_owns_new_recovery_but_existing_contexts_continue(env,monkeypatch):
    """main의 ZONE 회피와 예약 회피가 같은 순환에 취소 오더를 중복 발행하지 않는다."""
    e=env;a,b=setup(e);manager=e['coord'].deadlocks
    monkeypatch.setattr(manager,'route',lambda j,s:{'points':[{'x':3,'y':8,'theta':0}],'zones':[]})
    cycle={'deadlocks':[{'robots':['R1','R2']}],'stalls':[],'edges':[]}
    manager.tick(cycle,time.time(),zone_recovery=False)
    assert not manager.contexts() and not e['mqtt'].instants
    # 로드맵 작업은 정지 ACK를 확인하는 기존 회피 절차를 그대로 사용한다.
    a.traffic['roadmap']={'version':e['version']}
    assert e['coord']._resolve_deadlocks(cycle,time.time()) == []
    manager.tick(cycle,time.time(),zone_recovery=False)
    ctx=a.traffic['deadlock_recovery']
    assert ctx['phase']=='cancel' and len(e['mqtt'].instants)==2
    a.traffic.pop('roadmap')
    manager.tick(cycle,time.time(),zone_recovery=False)
    assert manager.contexts() and len(e['mqtt'].instants)==2


def test_calendar_predecessor_is_an_edge_without_physical_blocker(env):
    from fms_server.tests.test_reservation_strategy import enable,dispatch
    e=env;enable(e)
    first,_=dispatch(e)
    waiting,_=dispatch(e,'R2','west')
    waiting.traffic.pop('blocked_by',None)
    edges=e['coord'].traffic.wait_graph()
    assert any(x['from']=='R2' and x['to']=='R1' and x['resource'].startswith('reservation:') for x in edges)


def test_escape_route_uses_real_map_planner_and_avoids_peer_bodies(env):
    e=env;a,b=setup(e)
    e['registry'].location_store('hq').create('escape','f1',3,8,type='parking')
    route=e['coord'].deadlocks.route(a,e['fleet'].get('R1').state)
    assert route and route['points'][-1]['x']==3 and route['points'][-1]['y']==8
    assert not route['zones']


def test_recovery_rebases_only_unissued_calendar_after_canceled_owner_leaves():
    from fms_server.tests.test_reservations import reserve
    from fms_server.tests.test_reservation_reschedule import window
    from fms_server.reservations import ReservationTable
    table=ReservationTable()
    owner=reserve(table,(window('a',0,1000,0),),lookahead_nodes=1)
    table.grant(owner.order_id,0,{0})
    waiting=reserve(table,(window('a',0,1,0),),'two',lookahead_nodes=1)
    table.release_all(owner.order_id)
    changed=table.rebase_waiting(waiting.site_id,waiting.map_id,waiting.map_version,now=200.)
    assert len(changed)==1 and changed[0].start_at==200 and changed[0].start_at<waiting.start_at
    assert not changed[0].released and not changed[0].held_indices


def test_resume_intent_survives_stale_peer_and_manual_pause_wins(env):
    e=env;a,b=setup(e);c=e['coord'];manager=c.deadlocks
    state=e['fleet'].get('R2').state
    e['fleet'].apply_state(state.model_copy(update={'paused':True,'pause_source':PauseSource.FMS}))
    e['fleet']._robots['R2'].last_state_at=time.time()-10
    ctx={'map_id':'f1','peers':['R2'],'robots':['R1','R2'],'uid':state.map_id,'at':time.time()}
    manager._resume_peers(a,ctx)
    assert a.traffic['deadlock_resume']['peers']==['R2']
    manager.command_hold('R2','PAUSE')
    e['fleet'].apply_state(state.model_copy(update={'paused':True,'pause_source':PauseSource.FMS}))
    before=len(e['mqtt'].instants)
    manager._resume_peers(a,a.traffic['deadlock_resume'])
    assert len(e['mqtt'].instants)==before and 'deadlock_resume' not in a.traffic


def test_idle_cycle_member_is_tracked_for_actual_resolution(env,monkeypatch):
    e=env;a,b=setup(e);manager=e['coord'].deadlocks
    peer=e['fleet'].get('R2').state
    e['fleet'].apply_state(peer.model_copy(update={'state':RobotState.IDLE,'order_id':None}))
    monkeypatch.setattr(manager,'route',lambda j,s:{'points':[{'x':3,'y':8,'theta':0}],'zones':[]})
    manager.tick({'deadlocks':[{'robots':['R1','R2']}]},time.time())
    ctx=a.traffic['deadlock_recovery']
    assert ctx['peers']==[] and 'R2' in ctx['peer_positions']
    a.traffic.pop('deadlock_recovery');a.traffic['deadlock_monitor']=ctx
    e['fleet'].apply_state(peer.model_copy(update={'pose':peer.pose.model_copy(update={'x':14})}))
    manager.tick({'deadlocks':[]},time.time())
    assert ctx['done']


def test_escape_keeps_main_location_lease_until_body_leaves(env):
    e=env;a,b=setup(e);t=e['coord'].traffic
    key='hq/f1:east';t.station_leases[key]={'job':a.job_id,'robot':a.robot_id,'location':'east','site_id':'hq'}
    state=e['fleet'].get('R1').state
    near=state.model_copy(update={'pose':state.pose.model_copy(update={'x':13,'y':3})})
    assert not e['coord'].deadlocks._clear_old(a,near) and key in t.station_leases
    far=state.model_copy(update={'pose':state.pose.model_copy(update={'x':3,'y':8})})
    assert e['coord'].deadlocks._clear_old(a,far) and key not in t.station_leases
