"""점유 존 대기열: 줄 서기(선입선출)·먼저 올 로봇 우선·다른 방향 줄의 도착 순서."""
from fms_server.tests.test_traffic import BASE, dispatch, env, latest, leases, pose, zone_body  # noqa: F401

# 서쪽 gate 의 대기열: 대기 node (5,3) 뒤로 (4,3), (3,3). 오더 node 순서는 [줄 끝, 2번째, 대기, 출구, 목적지].
TAIL, SECOND, WAIT, EXIT, GOAL = range(5)


def queue_zone(e, queue=((4, 3), (3, 3))):
    body = zone_body(e['version'])
    body['gates'][0]['queue'] = [pose(x, y) for x, y in queue]
    r = e['client'].post(BASE + '/zones', json=body)
    assert r.status_code == 200, r.text
    e['registry'].register_robot('hq', 'R4', 'f1')
    # A(R1) 가 줄 끝에 가장 가깝고, C(R4) 가 B(R3) 보다 가깝다.
    for rid, x, y in [('R1', 2, 2), ('R2', 13, 7), ('R3', 0.5, 5), ('R4', 1, 1)]:
        e['report'](rid, x, y)
    return r.json()


def released(job):
    return [n.released for n in latest(job).nodes]


def at(e, job, node, x=None, y=None):
    """로봇이 오더의 node 에 도착해 서 있다고 보고한다."""
    order = latest(job)
    p = order.nodes[node].position
    e['report'](job.robot_id, p.x if x is None else x, p.y if y is None else y, order, node=node)


def kinds(e, robot):
    return sorted((v['kind'], v.get('seq')) for v in e['coord'].traffic.data['leases'].values()
                  if v['robot'] == robot and v['kind'] != 'floor')


def test_zone_api_stores_queue_and_rejects_bad_queue(env):
    zone = queue_zone(env)
    stored = env['registry'].map_store('hq').load_annotations('f1').zone_by_id(zone['zone_id'])
    assert [(q.x, q.y) for q in stored.gates[0].queue] == [(4, 3), (3, 3)]
    body = zone_body(zone['version'])
    body.update(x=1, width=0.5)
    body['gates'] = [dict(gate_id='g', wait=pose(0.5, 6), exit=pose(2.5, 6), queue=[pose(0.5, 6.3)])]
    r = env['client'].post(BASE + '/zones', json=body)
    assert r.status_code == 422 and '떨어뜨리' in r.text      # 대기 node 와 너무 가까운 자리
    body['gates'][0]['queue'] = [pose(1.2, 4)]               # 존 안
    assert env['client'].post(BASE + '/zones', json=body).status_code == 422


def test_robots_queue_in_arrival_order_and_move_up_when_zone_frees(env):
    queue_zone(env)
    a, oa = dispatch(env, 'R1', 'east')
    # 줄이 비었다: A 는 맨 앞(대기 node, x=5)으로 곧장 간다. 뒤 자리 node 는 대기 node 자리로 겹쳐 지나가지 않는다.
    assert [n.position.x for n in oa.nodes[:EXIT + 1]] == [5, 5, 5, 11]
    assert released(a) == [True, True, True, False, False]
    assert kinds(env, 'R1') == [('wait', WAIT)]
    # B 는 비어 있는 가장 앞자리(2번째, x=4)로 곧장 간다. 줄 끝(x=3)을 거치지 않는다.
    b, _ = dispatch(env, 'R3', 'east')
    assert [n.position.x for n in latest(b).nodes[:WAIT + 1]] == [4, 4, 5]
    assert released(b) == [True, True, False, False, False]
    assert b.traffic['waiting'] == '대기열 2번째 자리 대기'
    # C 는 2번째가 찼으니 3번째(줄 끝, x=3)로 간다.
    c, _ = dispatch(env, 'R4', 'east')
    assert [n.position.x for n in latest(c).nodes[:WAIT + 1]] == [3, 4, 5]
    assert released(c) == [True, False, False, False, False]
    assert c.traffic['waiting'] == '대기열 3번째 자리 대기'

    at(env, a, WAIT)                                     # A 가 맨 앞에서 존에 들어간다
    assert released(a)[EXIT] and leases(env, 'zone')[0]['robot'] == 'R1'
    at(env, b, SECOND)
    at(env, c, TAIL)
    env['coord'].tick_traffic()
    assert b.traffic['waiting'] == '대기열 2번째 자리 대기' and c.traffic['waiting'] == '대기열 3번째 자리 대기'

    # A 가 출구를 지나 존을 비우면 B 가 맨 앞으로 한 칸 당겨 (대기 node 1 m 앞) 바로 들어가고, C 는 B 가 비운 뒤 한 칸 당긴다.
    at(env, a, EXIT, x=12.6)
    env['coord'].tick_traffic()
    assert released(b)[EXIT] and leases(env, 'zone')[0]['robot'] == 'R3'
    assert released(c) == [True, False, False, False, False]   # B 가 아직 2번째 자리에 있다
    at(env, b, WAIT)
    env['coord'].tick_traffic()
    assert released(c) == [True, True, False, False, False]
    assert c.traffic['waiting'] == '대기열 2번째 자리 대기'


def test_previous_order_progress_does_not_release_new_queue_leases(env):
    queue_zone(env)
    a, order_a = dispatch(env, 'R1', 'east')
    b, order_b = dispatch(env, 'R3', 'east')
    def queue_leases():
        return {key: lease['at'] for key, lease in env['coord'].traffic.data['leases'].items()
                if lease['kind'] in ('wait', 'queue')}

    before = queue_leases()
    for job, order, x, y in ((a, order_a, 2, 2), (b, order_b, 0.5, 5)):
        env['report'](job.robot_id, x, y, order,
                      last_node_id='previous-order-n30', last_node_sequence_id=30)
    assert queue_leases() == before
    assert kinds(env, 'R1') == [('wait', WAIT)]
    assert kinds(env, 'R3') == [('queue', SECOND)]
    assert latest(a).nodes[TAIL].position.x == 5
    assert latest(b).nodes[TAIL].position.x == 4


def test_robot_ahead_still_on_next_slot_keeps_follower_back(env):
    queue_zone(env)
    a, _ = dispatch(env, 'R1', 'east')
    at(env, a, TAIL, x=4.0)                              # A 가 맨 앞으로 가는 길에 2번째 자리(x=4) 위를 지나는 중
    env['coord'].tick_traffic()
    b, _ = dispatch(env, 'R3', 'east')
    assert not any(released(b))                          # 2번째 자리에 A 가 서 있으니 잡지 않는다
    assert b.traffic['waiting'] == '대기 node 주변 확인 대기'
    at(env, a, WAIT)
    env['coord'].tick_traffic()
    assert released(b)[:2] == [True, True]


def test_other_gate_cannot_take_head_while_opposite_head_holds_it(env):
    r = env['client'].post(BASE + '/zones', json=zone_body(env['version']))
    assert r.status_code == 200, r.text
    env['report']('R1', 3, 3)                            # 새 맵 버전으로 다시 보고
    env['report']('R2', 13, 7)
    env['report']('R3', 8, 5)                            # 작업 없는 로봇이 존 안에 서 있어 둘 다 기다린다
    a, _ = dispatch(env, 'R1', 'east')                   # 서쪽 gate: 대기 (5,3) -> 출구 (11,3)
    b, _ = dispatch(env, 'R2', 'west')                   # 동쪽 gate: 대기 (11,7) -> 출구 (5,7)
    # 방향 잠금: 대기 node 를 먼저 잡은 쪽(R1, 먼저 배정)이 맨 앞을 쥐고, 반대쪽 R2 는 대기 node 를 잡지 못한다.
    # (서로의 대기 node 가 상대의 출구 자리라 둘이 동시에 맨 앞에 서면 교착한다)
    assert b.traffic['waiting'] == '반대 방향 통과 대기' and b.traffic['blocked_by'] == 'R1'
    at(env, a, 0)
    assert not latest(a).nodes[1].released and not latest(b).nodes[1].released
    env['report']('R3', 14, 9)                           # 존이 비었다
    env['coord'].tick_traffic()
    assert latest(a).nodes[1].released                   # 먼저 맨 앞을 잡은 R1 이 들어간다
    assert not latest(b).nodes[1].released
    assert leases(env, 'zone')[0]['robot'] == 'R1'


def test_ten_robots_pass_one_at_a_time_in_arrival_order(env):
    """10대가 한 존으로 몰린다: 첫 로봇은 바로 지나가고 나머지는 대기열에서 순서대로 당겨 들어간다.

    로봇은 허가된 마지막 node 까지 한 번에 이동한다고 흉내 낸다. 매 단계 존 안 로봇은 1대 이하,
    한 자리에 두 로봇이 서지 않아야 하고, 존 진입 순서는 (첫 배정 로봇, 그 뒤 줄 끝에 가까운 순)이다."""
    queue = [(4, 3), (3, 3), (2, 3), (1, 3)]
    body = zone_body(env['version'])
    body['gates'][0]['queue'] = [pose(x, y) for x, y in queue]
    r = env['client'].post(BASE + '/zones', json=body)
    assert r.status_code == 200, r.text
    starts = {f'Q{i}': (0.6 + 0.9 * (i % 5), 5.5 + 1.5 * (i // 5)) for i in range(10)}
    for rid, (x, y) in starts.items():
        env['registry'].register_robot('hq', rid, 'f1')
        env['report'](rid, x, y)
    # 실제 로봇은 대기 중에도 상태 heartbeat 를 계속 보낸다. 이 테스트는 10대의
    # 동기식 교통 계산만 반복하므로, 느린 coverage 환경에서 3초 liveness 만료가
    # FIFO 검증을 중단하지 않게 한다. 통신 stale 동작은 fleet 전용 테스트가 맡는다.
    env['fleet'].stale_after = float('inf')
    for rid, x, y in [('R1', 14, 9), ('R2', 14, 1), ('R3', 15, 5)]:
        env['report'](rid, x, y)
    jobs = {rid: dispatch(env, rid, 'east')[0] for rid in starts}
    node_counts = {rid: len(latest(job).nodes) for rid, job in jobs.items()}
    tail = queue[-1]
    first = 'Q0'
    rest = sorted((rid for rid in starts if rid != first),
                  key=lambda rid: ((starts[rid][0] - tail[0]) ** 2 + (starts[rid][1] - tail[1]) ** 2, jobs[rid].job_id))
    traffic = env['coord'].traffic
    entered, grant = [], traffic._zone_entered
    def record(zone_key, now):                          # 존 진입 허가 순서
        entered.append(traffic.data['leases'][zone_key]['robot'])
        grant(zone_key, now)
    traffic._zone_entered = record
    reached = {rid: -1 for rid in starts}
    for _ in range(200):
        for rid, job in jobs.items():
            order = latest(job)
            frontier = max((n.sequence_id for n in order.nodes if n.released), default=-1)
            if frontier > reached[rid]:
                if any(n.allowed_zone_ids for n in order.nodes[reached[rid] + 1:frontier + 1]):
                    env['report'](rid, 8, 3, order, node=max(reached[rid], 0))   # 존 한가운데를 지나는 중
                    assert [q for q in starts if 7 <= env['fleet'].get(q).state.pose.x <= 9] == [rid]
                reached[rid] = frontier
                p = order.nodes[frontier].position
                env['report'](rid, p.x, p.y, order, node=frontier)
                inside = [q for q in starts if 7 <= env['fleet'].get(q).state.pose.x <= 9]
                assert len(inside) <= 1                 # 존 안에는 한 대만
                spots = [(env['fleet'].get(q).state.pose.x, env['fleet'].get(q).state.pose.y) for q in starts
                         if reached[q] < node_counts[q] - 1]
                assert len(spots) == len(set(spots))    # 같은 자리에 두 대가 서지 않는다
        env['coord'].tick_traffic()
        if all(reached[rid] == node_counts[rid] - 1 for rid in starts):
            break
    # 존 진입 순서는 줄에 선 순서(선입선출)다. 자리가 비어 있으면 배정 순서대로 곧장 자리에 서고,
    # 줄이 찬 뒤에는 줄 끝에 가까운 로봇부터 선다.
    tickets = sorted(jobs, key=lambda rid: (jobs[rid].traffic['crossings'][0]['ticket'], jobs[rid].job_id))
    assert entered == tickets and entered[0] == first


def test_autodoor_queue_point_theta_is_stored_and_overrides_default_heading(env):
    body = dict(base_version=env['version'], name='문', type='autodoor', x=7, y=4, width=2, height=2,
                door_queues=[[dict(x=5.2, y=5, theta=1.5), dict(x=4.2, y=5)], []])   # 첫 자리만 직접 돌린 방향
    r = env['client'].post(BASE + '/zones', json=body)
    assert r.status_code == 200, r.text
    door = env['registry'].map_store('hq').load_annotations('f1').zone_by_id(r.json()['zone_id']).door
    assert [q.theta for q in door.queue_a] == [1.5, None]
    poses = door.gates()[0].queue
    assert poses[0].theta == 1.5                                  # 지정한 방향
    assert abs(poses[1].theta) < 1e-9                             # 지정 안 한 자리는 앞 자리(+x 쪽)를 바라본다
    body['door_queues'][0][0]['theta'] = 'nan'
    assert env['client'].post(BASE + '/zones', json=body).status_code == 422


def test_autodoor_queue_lines_up_behind_entry_node(env):
    body = dict(base_version=env['version'], name='문', type='autodoor', x=7, y=4, width=2, height=2,
                door_queues=[[dict(x=5.2, y=5), dict(x=4.2, y=5)], []])   # 진입점 A (6.2,5) 뒤로 두 자리
    r = env['client'].post(BASE + '/zones', json=body)
    assert r.status_code == 200, r.text
    door = env['registry'].map_store('hq').load_annotations('f1').zone_by_id(r.json()['zone_id']).door
    assert [(q.x, q.y) for q in door.queue_a] == [(5.2, 5), (4.2, 5)] and door.queue_b == []
    env['registry'].location_store('hq').create('door-east', 'f1', 13, 5, 0)
    for rid, x, y in [('R1', 3, 4), ('R2', 13, 9), ('R3', 2.5, 6)]:
        env['report'](rid, x, y)
    a, oa = dispatch(env, 'R1', 'door-east')
    assert [n.position.x for n in oa.nodes[:4]] == [6.2, 6.2, 6.2, 9.8]   # 줄이 비어 진입점으로 곧장
    assert released(a) == [True, True, True, False, False]      # 자동문은 진입점에서 서서 문을 연다
    b, _ = dispatch(env, 'R3', 'door-east')
    assert [n.position.x for n in latest(b).nodes[:3]] == [5.2, 5.2, 6.2]   # 진입점 바로 뒤 자리로 곧장
    assert released(b) == [True, True, False, False, False]
    assert b.traffic['waiting'] == '대기열 2번째 자리 대기'


def test_route_failure_is_not_retried_every_second(env):
    """경로를 못 만드는 게시물을 매초 모든 로봇으로 다시 계산하면 락을 수 초 잡아 실시간 맵이 끊긴다."""
    from fms_server.task import ROUTE_RETRY_SECONDS, RouteBlocked
    coord, calls = env['coord'], []

    def fail(job_id, robot_id):
        calls.append(robot_id)
        raise RouteBlocked('경로 없음', robot_specific=False)

    coord.dispatch = fail
    job = env['jobs'].create('hq', [dict(type='move', target='east')], None, auto_assign=True)
    t0 = 1_000_000.0
    coord.allocate_pending(t0)
    assert len(calls) == 1 and env['jobs'].get(job.job_id).error == '경로 없음'   # 다른 로봇은 시도하지 않는다
    coord.allocate_pending(t0 + 5)
    assert len(calls) == 1
    coord.allocate_pending(t0 + ROUTE_RETRY_SECONDS + 1)
    assert len(calls) == 2
    r = env['client'].post(BASE + '/zones', json=zone_body(env['version']))   # 맵이 바뀌면 바로 다시 시도
    assert r.status_code == 200, r.text
    coord.allocate_pending(t0 + ROUTE_RETRY_SECONDS + 2)
    assert len(calls) == 3


def test_goal_inside_gate_zone_queues_behind_entry_node_and_next_job_leaves_through_exit(env):
    """존 안 목적지도 입구 node 뒤에서 줄을 선다. 안에서 작업을 마친 로봇이 다음 작업을 받으면 출구 node 로 나가고 뒤 로봇이 들어간다."""
    from fms_server.task import JobStatus
    queue_zone(env)
    env['registry'].location_store('hq').create('inside', 'f1', 8, 3, 0)
    a, oa = dispatch(env, 'R1', 'inside')
    # 노드 순서: [줄 끝, 2번째, 입구 (5,3), 목적지 (8,3)] — 방향과 상관없이 입구 node 를 거친다. 줄이 비어 입구로 곧장 간다
    assert [(n.position.x, n.position.y) for n in oa.nodes[:4]] == [(5, 3), (5, 3), (5, 3), (8, 3)]
    b, _ = dispatch(env, 'R3', 'inside')
    assert b.traffic['waiting'] == '대기열 2번째 자리 대기'                      # 입구 바로 뒤 자리로 곧장 간다
    at(env, a, SECOND, x=4.2)
    assert released(a)[3] and leases(env, 'zone')[0]['robot'] == 'R1'
    at(env, a, WAIT)
    env['coord'].tick_traffic()
    assert released(b) == [True, True, False, False]                             # B 가 줄에서 기다린다
    assert b.traffic['waiting'] == '대기열 2번째 자리 대기'
    at(env, b, TAIL)
    at(env, b, SECOND)
    # A 가 목적지에서 작업을 마치고 다음 작업(출구로 나가는 길)을 받는다: 존 허가를 이어받아 출구 node 로 나간다
    at(env, a, 3)
    a.status = JobStatus.SUCCESS
    env['jobs'].save(a)
    env['report']('R1', 8, 3)                                                    # 작업을 마치고 존 안에 서 있다
    out, oo = dispatch(env, 'R1', 'east')
    assert (oo.nodes[0].position.x, oo.nodes[0].position.y) == (11, 3)           # 출구 node 부터
    env['coord'].tick_traffic()
    assert released(out)[0] and leases(env, 'zone')[0]['robot'] == 'R1'
    assert not released(b)[3]                                                    # 아직 A 가 안에 있다
    at(env, out, 0, x=12.6)
    env['coord'].tick_traffic()
    assert released(b)[3] and leases(env, 'zone')[0]['robot'] == 'R3'


def test_opposite_direction_waits_in_queue_instead_of_taking_the_head_node(env):
    """방향 잠금: 서쪽 gate 의 로봇이 맨 앞(대기 node)을 쥐고 있으면, 동쪽 gate 로 온 로봇은 대기 node(= 상대의 출구 자리)에
    서지 않고 대기열 뒤쪽 자리에서 기다린다. 상대가 존을 나가면 맨 앞으로 나가 들어간다."""
    body = zone_body(env['version'])
    body['gates'][0]['queue'] = [pose(4, 3), pose(3, 3)]
    body['gates'][1]['queue'] = [pose(12, 7), pose(13, 7)]
    r = env['client'].post(BASE + '/zones', json=body)
    assert r.status_code == 200, r.text
    for rid, x, y in [('R1', 2, 2), ('R2', 14, 8), ('R3', 0.5, 5)]:
        env['report'](rid, x, y)
    a, oa = dispatch(env, 'R1', 'east')          # 서쪽 gate: 대기 (5,3) -> 출구 (11,3)
    assert kinds(env, 'R1') == [('wait', WAIT)]
    b, ob = dispatch(env, 'R2', 'west')          # 동쪽 gate: 대기 (11,7) -> 출구 (5,7)
    # B 의 대기 node(11,7)는 A 의 출구 쪽이다: 맨 앞을 잡지 않고 대기열 2번째 자리에서 기다린다
    assert ('wait', WAIT) not in kinds(env, 'R2')
    assert b.traffic['waiting'] == '대기열 2번째 자리 대기' and b.traffic['blocked_by'] == 'R1'
    at(env, a, SECOND, x=4.2)
    at(env, a, WAIT)
    env['coord'].tick_traffic()
    assert ('wait', WAIT) not in kinds(env, 'R2')          # A 가 존을 쓰는 동안은 계속 기다린다
    at(env, a, EXIT, x=12.6)                               # A 가 출구를 지나 존을 비운다
    env['coord'].tick_traffic()
    assert ('wait', WAIT) in kinds(env, 'R2') or leases(env, 'zone')[0]['robot'] == 'R2'   # B 가 맨 앞으로 나간다


def test_robot_does_not_hold_queue_before_finishing_actions_ahead_of_it(env):
    """줄 앞에 상·하차 같은 동작이 남은 로봇은 대기열 자리를 미리 잡지 않는다. 동작을 마치면 줄에 선다.
    (멀리서 줄 전체를 묶어, 동작을 마친 다른 로봇이 그 줄에 못 들어가 동작 지점을 막는 정체를 막는다)"""
    queue_zone(env)
    env['registry'].location_store('hq').create('dock', 'f1', 2, 5, 0)
    job = env['jobs'].create('hq', [dict(type='pickup', target='dock', duration=1), dict(type='move', target='east')], 'R1')
    env['coord'].dispatch(job.job_id)
    order = latest(job)
    pick = next(n.sequence_id for n in order.nodes if n.action is not None)
    assert kinds(env, 'R1') == []                       # 상차 전에는 줄 자리를 잡지 않는다
    assert order.nodes[pick].released                    # 상차 지점까지는 간다
    assert job.traffic.get('waiting') is None            # 대기가 아니라 줄로 다가가는 중
    p = order.nodes[pick].position
    env['report']('R1', p.x, p.y, order, node=pick)      # 상차를 마쳤다
    env['coord'].tick_traffic()
    assert ('wait', pick + 3) in kinds(env, 'R1') or any(k == 'queue' for k, _ in kinds(env, 'R1'))
