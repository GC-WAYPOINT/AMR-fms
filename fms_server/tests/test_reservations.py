"""FR-S-06 시간창·용량·단일 점유 통로·원자적 예약 회귀 시험."""
from concurrent.futures import ThreadPoolExecutor
import json
import math

import pytest

from fms_server.reservations import Reservation, ReservationError, ReservationTable, path_slots
from fms_server.roadmaps import Edge, Node, Roadmap


def graph(*, single=False, capacity=1):
    return Roadmap(map_id='hall', map_version='v1', nodes=[
        Node(node_id=key, x=x, y=y, capacity=capacity)
        for key, x, y in [('a',0,0), ('b',3,0), ('c',6,0), ('d',6,3)]], edges=[
        Edge(edge_id='ab', from_node='a', to_node='b', length=3, width=1, single_occupancy=single),
        Edge(edge_id='bc', from_node='b', to_node='c', length=3, width=1, single_occupancy=single),
        Edge(edge_id='cd', from_node='c', to_node='d', length=3, width=1)])


def slots(g=None, path=('a','b','c'), **kwargs):
    return path_slots(g or graph(), path, speed=1., robot_length=.7, **kwargs)


def reserve(table, resources, order='one', *, site='hq', version='v1', t0=100, **kwargs):
    return table.reserve(site_id=site, map_id='hall', map_version=version, robot_id='R-'+order,
                         order_id=order, job_id='J-'+order, slots=resources, t0=t0, **kwargs)


def test_marked_corridor_extends_through_unmarked_chain_to_both_junction_exits():
    g=Roadmap(map_id='hall',map_version='v1',nodes=[
        Node(node_id=k,x=x,y=y) for k,x,y in
        [('a',0,0),('b',3,0),('c',6,0),('d',9,0),('e',12,0),('f',15,0),('p',3,3),('q',12,3)]],
        edges=[Edge(edge_id=a+b,from_node=a,to_node=b,length=3,width=1,
                    single_occupancy=(a,b)==('c','d'))
               for a,b in [('a','b'),('b','c'),('c','d'),('d','e'),('e','f'),('b','p'),('e','q')]])
    resources=slots(g,path=('a','b','c','d','e','f'))
    group=[s for s in resources if s.group_id]
    assert {s.resource for s in group}=={'ab','bc','cd','de','ef'}
    assert {s.sequence for s in group}=={0} and {s.path_end for s in group}=={5}


def test_length_speed_turn_action_and_safety_margin():
    resources = slots(path=('a','b','c','d'), dwell={1:2.}, end_heading=math.pi)
    first = next(s for s in resources if s.resource == 'ab')
    assert (first.expected_enter, first.expected_exit) == (0, 3)
    assert first.enter == pytest.approx(-1.2)
    assert first.exit == pytest.approx(4.2)
    last = next(s for s in resources if s.kind == 'NODE' and s.resource == 'd')
    assert last.expected_enter == pytest.approx(11+math.pi/2)
    assert last.expected_exit == pytest.approx(11+math.pi)


def test_same_resource_windows_do_not_overlap_and_read_does_not_reserve():
    table = ReservationTable()
    a = reserve(table, slots())
    before = table.plans()
    assert table.items('hq', 'hall', now=100)
    assert table.plans() == before
    b = reserve(table, slots(), 'two')
    assert b.delay > 0
    for left in a.slots:
        for right in b.slots:
            if left.conflict_key == right.conflict_key:
                assert left.exit <= right.enter or right.exit <= left.enter


def test_single_occupancy_corridor_is_reserved_as_a_whole_for_opposite_directions():
    table = ReservationTable()
    a = reserve(table, slots(graph(single=True)))
    edges = [s for s in a.slots if s.kind == 'EDGE']
    assert {(s.enter, s.exit) for s in edges} == {(98.8, 107.2)}
    b = reserve(table, slots(graph(single=True), path=('c','b','a'), heading=math.pi), 'two')
    assert min(s.enter for s in b.slots if s.kind == 'EDGE') >= max(s.exit for s in edges)


def test_parallel_reverse_edge_ids_share_the_same_physical_resource():
    g = graph()
    g.edges[0].direction = 'ONEWAY'
    g.edges.append(Edge(edge_id='ba', from_node='b', to_node='a', length=3, width=1, direction='ONEWAY'))
    table = ReservationTable()
    a = reserve(table, slots(g, path=('a','b')))
    b = reserve(table, slots(g, path=('b','a'), heading=math.pi), 'two')
    edge_a = next(s for s in a.slots if s.kind == 'EDGE')
    edge_b = next(s for s in b.slots if s.kind == 'EDGE')
    assert edge_b.enter >= edge_a.exit


def test_limited_edge_speed_affects_duration_and_length_margin():
    g = graph()
    g.edges[0].speed_limit = .5
    edge = next(s for s in slots(g) if s.resource == 'ab')
    assert edge.expected_exit-edge.expected_enter == 6
    assert edge.expected_enter-edge.enter == pytest.approx(1.9)


def test_node_capacity_allows_two_robots_but_delays_third():
    table = ReservationTable()
    resources = slots(graph(capacity=2), path=('a',), dwell={0:5})
    assert reserve(table, resources).delay == 0
    assert reserve(table, resources, 'two').delay == 0
    assert reserve(table, resources, 'three').delay > 0


def test_site_and_map_version_do_not_share_a_calendar():
    table = ReservationTable()
    resources = slots()
    reserve(table, resources)
    assert reserve(table, resources, 'two', site='other').delay == 0
    assert reserve(table, resources, 'three', version='v2').delay == 0


def test_failed_reservation_is_atomic_and_duplicate_order_is_rejected():
    table = ReservationTable()
    reserve(table, slots())
    before = table.plans()
    with pytest.raises(ReservationError):
        reserve(table, slots(), 'two', max_wait=0)
    with pytest.raises(ReservationError):
        reserve(table, slots())
    assert table.plans() == before


def test_concurrent_reserve_calls_cannot_double_book():
    table = ReservationTable()
    with ThreadPoolExecutor(max_workers=4) as pool:
        plans = list(pool.map(lambda n: reserve(table, slots(), str(n)), range(8)))
    for i, a in enumerate(plans):
        for b in plans[i+1:]:
            for left in a.slots:
                for right in b.slots:
                    if left.conflict_key == right.conflict_key:
                        assert left.exit <= right.enter or right.exit <= left.enter


def test_snapshot_roundtrip_and_no_ttl_release():
    table = ReservationTable()
    plan = reserve(table, slots())
    table.mark_released(plan.order_id)
    original = table.plans()[0]
    restored = Reservation.restore(json.loads(json.dumps(original.snapshot())))
    again = ReservationTable()
    again.restore(restored)
    assert again.plans() == (original,)
    assert again.items('hq','hall',now=10000)
    assert again.plans() == (original,)
    again.release_all(plan.order_id)
    assert not again.plans()


@pytest.mark.parametrize('value', [0, -1, float('nan'), float('inf'), True, None])
def test_invalid_speed_cannot_create_a_time_window(value):
    with pytest.raises(ReservationError):
        path_slots(graph(), ['a','b'], speed=value, robot_length=.7)


def test_wrong_direction_missing_node_and_invalid_action_time_are_rejected():
    g = graph()
    g.edges[0].direction = 'ONEWAY'
    with pytest.raises(ReservationError):
        slots(g, path=('b','a'))
    with pytest.raises(ReservationError):
        slots(g, path=('missing',))
    with pytest.raises(ReservationError):
        slots(dwell={10:3})


def test_required_command_heading_and_wait_are_included_before_next_edge():
    resources = slots(path=('a','b','c'),forced_headings={1:math.pi},dwell={1:2.})
    second = next(s for s in resources if s.resource == 'bc')
    assert second.expected_enter == pytest.approx(5+2*math.pi)


def test_invalid_recovered_window_is_rejected_and_overdue_pending_is_visible():
    table = ReservationTable()
    plan = reserve(table,slots())
    data = plan.snapshot()
    data['slots'][0]['exit'] = float('nan')
    with pytest.raises(ReservationError):
        Reservation.restore(data)
    items = table.items('hq','hall',now=10000)
    assert items and all(i['overdue'] and not i['released'] for i in items)


def test_repeated_corridor_visits_have_separate_entry_and_exit_groups():
    g=graph(single=True)
    resources=slots(g,path=('a','b','c','d','c','b','a'))
    groups={s.group_id for s in resources if s.group_id}
    assert len(groups)==2
    # 각 방문은 통로 전체와 그 방문의 출구 연결선을 포함한다.
    for group in groups:
        members=[s for s in resources if s.group_id==group]
        assert {s.resource for s in members}>={'ab','bc','cd'}
        assert len({(s.sequence,s.path_end) for s in members})==1


def test_permission_state_is_monotone_and_passed_resources_are_removed_from_live_snapshot():
    from dataclasses import replace
    resources=tuple(replace(s,entry_seq=max(0,s.sequence-1),exit_seq=s.sequence) for s in slots())
    table=ReservationTable()
    plan=reserve(table,resources,lookahead_nodes=3)
    plan=table.grant(plan.order_id,1,{0,1})
    with pytest.raises(ReservationError):
        table.grant(plan.order_id,0,{0})
    plan=table.progress(plan.order_id,0,101.,{0})
    assert 0 in plan.cleared_slots and 0 not in plan.held_indices
    assert all(row['slot_index']!=0 for row in table.items('hq','hall',now=102.))
    assert Reservation.restore(json.loads(json.dumps(plan.snapshot())))==plan
    with pytest.raises(ReservationError):
        table.grant(plan.order_id,2,{0})


def test_partial_permissions_cannot_be_restored_without_order_resource_mapping():
    table=ReservationTable()
    plan=reserve(table,slots())
    data=plan.snapshot()
    data['lookahead_nodes']=3
    with pytest.raises(ReservationError):
        Reservation.restore(data)


def test_late_robot_pushes_back_only_future_windows():
    """FR-S-08: 예약보다 늦으면 아직 허가하지 않은 뒤 자원만 미루고, 허가한 자원은 이탈 시각만 늘린다."""
    from dataclasses import replace
    resources = tuple(replace(s, entry_seq=max(0, s.sequence-1), exit_seq=s.sequence) for s in slots())
    table = ReservationTable()
    plan = reserve(table, resources, lookahead_nodes=3)
    plan = table.grant(plan.order_id, 0, {i for i, s in enumerate(plan.slots) if s.entry_seq == 0})
    nxt = min((s for s in plan.slots if s.kind == 'NODE' and s.exit_seq > plan.last_progress),
              key=lambda s: s.expected_enter)
    assert table.replan(plan.order_id, nxt.expected_enter + 1.5) is None          # 여유 안이면 그대로
    result = table.replan(plan.order_id, nxt.expected_enter + 5)
    assert result is not None
    new, shift = result
    assert shift == pytest.approx(5)
    for i, (old, s) in enumerate(zip(plan.slots, new.slots)):
        if i in plan.held_slots:
            assert s.enter == old.enter and s.exit == pytest.approx(old.exit + 5)
        else:
            assert s.enter == pytest.approx(old.enter + 5) and s.exit == pytest.approx(old.exit + 5)
    assert new.grant_end == plan.grant_end and new.held_slots == plan.held_slots
    assert table.replan(plan.order_id, nxt.expected_enter + 5) is None             # 한 번 미루면 다시 늦기 전까지 그대로


def test_replan_respects_other_robots_windows():
    from dataclasses import replace
    table = ReservationTable()
    mine = tuple(replace(s, entry_seq=max(0, s.sequence-1), exit_seq=s.sequence) for s in slots())
    plan = reserve(table, mine, lookahead_nodes=3)
    plan = table.grant(plan.order_id, 0, {i for i, s in enumerate(plan.slots) if s.entry_seq == 0})
    other = reserve(table, slots(path=('d', 'c')), 'two', t0=100)                 # 내 뒤 자원 c 를 먼저 쓴 계획
    nxt = min((s for s in plan.slots if s.kind == 'NODE' and s.exit_seq > plan.last_progress),
              key=lambda s: s.expected_enter)
    new, shift = table.replan(plan.order_id, nxt.expected_enter + 3)
    c_mine = [s for i, s in enumerate(new.slots) if s.resource == 'c' and i not in plan.held_slots]
    c_other = [s for s in other.slots if s.conflict_key == c_mine[0].conflict_key]
    assert all(a.exit <= b.enter or b.exit <= a.enter for a in c_mine for b in c_other)   # 용량 1 자원이 겹치지 않는다
    assert shift >= 3


def test_dry_reserve_reports_wait_without_changing_table():
    """FN-22 dry_reserve: 같은 자원을 쓰는 예약이 있으면 대기(초)를 계산하되 테이블은 그대로 둔다 (FR-S-22)."""
    table = ReservationTable()
    first = reserve(table, slots())
    before = [p.snapshot() for p in table.plans()]
    wait = table.dry_reserve(site_id='hq', map_id='hall', map_version='v1', slots=slots(), t0=100)
    assert wait > 0
    assert [p.snapshot() for p in table.plans()] == before
    second = reserve(table, slots(), 'two')
    assert math.isclose(second.start_at - 100, wait)            # 실제 예약과 같은 대기
    assert table.dry_reserve(site_id='hq', map_id='hall', map_version='v2', slots=slots(), t0=100) == 0
    assert first.order_id == 'one'
