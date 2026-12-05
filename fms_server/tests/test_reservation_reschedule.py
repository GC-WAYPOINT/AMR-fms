"""FR-S-08: 지연 전파는 원자적이고 실제 사용권·해제 증거를 보존한다."""
from dataclasses import replace
import json

import pytest

from fms_server.reservations import Reservation, ReservationError, ReservationTable, ResourceSlot
from fms_server.tests.test_reservations import reserve, slots


def mapped():
    return tuple(replace(s,entry_seq=max(0,s.sequence),exit_seq=s.sequence+(s.kind=='EDGE')) for s in slots())


def test_delay_preserves_grant_and_cleared_slots_and_moves_waiting_calendar():
    table=ReservationTable()
    first=reserve(table,mapped(),lookahead_nodes=3)
    waiting=reserve(table,mapped(),'two',lookahead_nodes=3)
    first=table.grant(first.order_id,1,{0,1,2})
    first=table.progress(first.order_id,0,101.,{0})
    changed=table.delay(first.order_id,5.,now=105.)
    after={p.order_id:p for p in table.plans()}
    assert {p.order_id for p in changed}=={'one','two'}
    assert after['one'].grant_end==first.grant_end and after['one'].held_indices==first.held_indices
    assert after['one'].cleared_slots==first.cleared_slots
    assert after['one'].slots[0]==first.slots[0]
    for i in first.held_indices:
        assert after['one'].slots[i].enter==first.slots[i].enter
        assert after['one'].slots[i].exit==first.slots[i].exit+5
    assert after['two'].start_at>waiting.start_at
    assert after['two'].grant_end==-1 and not after['two'].held_indices
    for a in after['one'].slots[1:]:
        for b in after['two'].slots:
            if a.conflict_key==b.conflict_key:
                assert a.exit<=b.enter or b.exit<=a.enter
    for p in changed:
        assert p.reschedule_count==1 and p.rescheduled_at==105.
        assert Reservation.restore(json.loads(json.dumps(p.snapshot())))==p


def window(key,enter,exit,seq):
    return ResourceSlot('NODE',key,enter,exit,enter,exit,seq,1,'node:'+key,((seq*3.,0.),),
                        entry_seq=seq,exit_seq=seq)


def test_future_suffix_yields_to_already_granted_peer_without_moving_peer_rights():
    table=ReservationTable()
    first=reserve(table,(window('a',0,10,0),window('b',20,25,1)),lookahead_nodes=1)
    first=table.grant(first.order_id,0,{0})
    peer=reserve(table,(window('b',0,5,0),),'two',t0=200,lookahead_nodes=1)
    peer=table.grant(peer.order_id,0,{0})
    table.delay(first.order_id,80.,now=180.)
    after={p.order_id:p for p in table.plans()}
    assert after['two']==peer
    assert after['one'].slots[0].enter==100 and after['one'].slots[0].exit==190
    assert after['one'].slots[1].enter>=peer.slots[0].exit
    assert after['one'].grant_not_before>180 and after['one'].grant_end==0


def test_failure_does_not_partially_retime_any_plan_or_revoke_permissions():
    table=ReservationTable()
    first=reserve(table,(window('a',0,5,0),),lookahead_nodes=1)
    first=table.grant(first.order_id,0,{0})
    peer=reserve(table,(window('a',0,5,0),),'two',t0=110,lookahead_nodes=1)
    table.grant(peer.order_id,0,{0})
    before=table.plans()
    with pytest.raises(ReservationError,match='이미 확보한'):
        table.delay(first.order_id,10.,now=110.)
    assert table.plans()==before


def test_wait_limit_failure_is_atomic():
    table=ReservationTable()
    first=reserve(table,mapped(),lookahead_nodes=3)
    reserve(table,mapped(),'two',lookahead_nodes=3)
    table.grant(first.order_id,1,{0,1})
    before=table.plans()
    with pytest.raises(ReservationError):
        table.delay(first.order_id,20.,now=120.,max_wait=0.)
    assert table.plans()==before


def test_other_site_version_and_unrelated_resource_keep_their_original_calendar():
    table=ReservationTable()
    first=reserve(table,mapped(),lookahead_nodes=3)
    for name,changes in [('site',{'site':'other'}),('version',{'version':'other'})]:
        reserve(table,mapped(),name,lookahead_nodes=3,**changes)
    reserve(table,(window('unrelated',0,1,0),),'elsewhere',lookahead_nodes=1)
    before={p.order_id:p for p in table.plans()}
    changed=table.delay(first.order_id,5.,now=105.)
    assert [p.order_id for p in changed]==['one']
    assert all(p==before[p.order_id] for p in table.plans() if p.order_id!='one')


def test_corridor_group_keeps_one_time_window_after_delay():
    from fms_server.tests.test_reservations import graph
    table=ReservationTable()
    resources=tuple(replace(s,entry_seq=max(0,s.sequence),exit_seq=s.path_end or s.sequence)
                    for s in slots(graph(single=True)))
    first=reserve(table,resources,lookahead_nodes=3)
    group={i for i,s in enumerate(first.slots) if s.group_id}
    table.grant(first.order_id,0,group)
    after=table.delay(first.order_id,7.,now=107.)[0]
    assert len({(after.slots[i].enter,after.slots[i].exit) for i in group})==1
    assert after.held_indices==group


@pytest.mark.parametrize('seconds',[0,-1,float('nan'),float('inf'),True])
def test_bad_delay_keeps_original_schedule(seconds):
    table=ReservationTable()
    first=reserve(table,mapped(),lookahead_nodes=3)
    before=table.plans()
    with pytest.raises(ReservationError):
        table.delay(first.order_id,seconds,now=100.)
    assert table.plans()==before


def test_previous_snapshot_without_delay_fields_can_still_be_restored():
    table=ReservationTable()
    first=reserve(table,mapped(),lookahead_nodes=3)
    data=first.snapshot()
    for key in ('reschedule_count','rescheduled_at','grant_not_before'):
        data.pop(key)
    assert Reservation.restore(data)==first
