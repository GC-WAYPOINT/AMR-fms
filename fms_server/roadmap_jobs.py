"""저장된 로드맵을 기존 FMS 작업 Order에 연결한다. 점유 존 허가는 traffic이 담당한다."""
from __future__ import annotations

import math

from common.schemas import ActionType, OrderNode, Pose
from fms_server.mapkit.roadmap import visible, walkable
from fms_server.planner import NoPathError, Planner
from fms_server.roadmaps import Edge, Node, RoadmapNotFound, RoadmapStore


def _waypoint_indices(points, model, free):
    """선택한 통로에서 15cm 이내인 직선 중간점만 생략한다. 원래 끝점은 보존한다.

    공식 로봇은 Order 노드마다 정지한다. 그래프의 3m 분할점을 전부 보내지 않되,
    꺾임·되돌아감과 차체 폭으로 팽창한 격자의 장애물은 가로지르지 않는다.
    """
    keep = {0, len(points)-1}
    pending = [(0, len(points)-1)]
    while pending:
        first, last = pending.pop()
        if last-first < 2:
            continue
        a, b = points[first], points[last]
        dx, dy = b.x-a.x, b.y-a.y
        length2 = dx*dx + dy*dy
        farthest, deviation = first+1, -1.0
        for i in range(first+1, last):
            p = points[i]
            t = min(1.0, max(0.0, ((p.x-a.x)*dx+(p.y-a.y)*dy)/length2)) if length2 else 0.0
            distance = math.hypot(p.x-a.x-t*dx, p.y-a.y-t*dy)
            if distance > deviation:
                farthest, deviation = i, distance
        if deviation <= 0.15:
            if visible(free, model.world_to_pixel(a.x, a.y), model.world_to_pixel(b.x, b.y)):
                continue
            farthest = (first+last)//2
        keep.add(farthest)
        pending.extend(((first, farthest), (farthest, last)))
    return sorted(keep)


def prepare(registry, job, order, map_id, state, edge_delays=None, app_db=None, *, full_path=False):
    """반환 sources는 확장 노드 번호→원래 명령 번호. 삽입 경유점은 진행률에 세지 않는다."""
    root = registry._sites_root.parent
    if not (root/'fms.db').is_file():
        return order, None
    store = registry.map_store(job.site_id)
    version = store.active_version(map_id)
    roadmaps = RoadmapStore(root, app_db=app_db)
    if not roadmaps.is_enabled_for_jobs(map_id, version):
        return order, None
    try:
        graph = roadmaps.load(map_id, version)
    except RoadmapNotFound:
        return order, None
    if not graph.use_for_jobs:
        return order, None
    model = store.load_map_model(map_id, version)
    free, _ = walkable(model, state.width)
    original_nodes = list(graph.nodes)
    poses = {n.node_id: n for n in original_nodes}

    def attach(pose, name):
        pixel = model.world_to_pixel(pose.x, pose.y)
        if not visible(free, pixel, pixel):
            raise NoPathError('출발/목적지가 로드맵 생성 차체 폭으로 주행할 수 없는 위치입니다.')
        for n in original_nodes:
            if model.world_to_pixel(n.x, n.y) == pixel:
                return n.node_id
        # 벽을 사이에 둔 최근접 노드에 연결하지 않는다. 가시선이 확보된 가장 가까운 노드만 연결한다.
        candidates = sorted(original_nodes, key=lambda n: (math.hypot(n.x-pose.x, n.y-pose.y), n.node_id))
        target = next((n for n in candidates if visible(free, pixel, model.world_to_pixel(n.x, n.y))), None)
        if target is None:
            raise NoPathError('현재 위치를 로드맵에 안전하게 연결할 수 없습니다. 그래프를 다시 생성하세요.')
        # 예약 전략에서는 오더 사이에도 같은 좌표를 같은 임시 자원으로 식별한다.
        key = (f'__pose-{float(pose.x).hex()}-{float(pose.y).hex()}' if full_path else f'__{name}')
        if full_path and key in poses:
            return key
        while key in poses:
            key += '_'
        graph.nodes.append(Node(node_id=key, x=pose.x, y=pose.y))
        poses[key] = graph.nodes[-1]
        graph.edges.append(Edge(edge_id=f'{key}-connector', from_node=key, to_node=target.node_id,
                                length=math.hypot(target.x-pose.x, target.y-pose.y), width=state.width))
        return key

    nodes, sources, paths, path_orders = [], {}, [], []
    previous = state.pose
    for original in order.nodes:
        action = original.action
        goal = original.position
        target = goal
        if action and action.action_type in (ActionType.DOCK, ActionType.PARK):
            offset = float(action.params.get('undock_distance', 0))
            if action.params.get('entry', 'FORWARD') == 'FORWARD':
                offset = -offset
            target = Pose(x=goal.x+offset*math.cos(goal.theta), y=goal.y+offset*math.sin(goal.theta), theta=goal.theta)
        start_id = attach(previous, f'start-{original.sequence_id}')
        end_id = attach(target, f'goal-{original.sequence_id}')
        path = Planner(graph).plan(map_id, start_id, end_id, robot_width=state.width, edge_delays=edge_delays)
        paths.append(path)
        path_ids = [None]*len(path)
        # 전체 A* 경로는 paths에 남기고, 전송할 이동 경유점만 줄인다.
        points = [previous, *(poses[n] for n in path[1:-1]), target]
        indices = range(1, len(points)-1) if full_path else _waypoint_indices(points, model, free)[1:-1]
        intermediates = [points[i] for i in indices]
        # 도킹 진입 시작점과 원래 목적지·액션은 정지 지점이므로 반드시 유지한다.
        if target is not goal:
            intermediates.append(target)
        for index, n in enumerate(intermediates):
            nxt = intermediates[index+1] if index+1 < len(intermediates) else target
            heading = math.atan2(nxt.y-n.y, nxt.x-n.x) if math.hypot(nxt.x-n.x, nxt.y-n.y) > 1e-9 else target.theta
            seq = len(nodes)
            nodes.append(OrderNode(node_id=f'{order.order_id}-roadmap-{seq}', sequence_id=seq, released=True,
                                   position=Pose(x=n.x, y=n.y, theta=heading)))
            if full_path and index+1 < len(path)-1:
                path_ids[index+1] = nodes[-1].node_id
        seq = len(nodes)
        nodes.append(original.model_copy(update={'sequence_id': seq}, deep=True))
        path_ids[-1] = nodes[-1].node_id
        path_orders.append(path_ids)
        sources[seq] = original.sequence_id
        previous = target if target is not goal else goal
        if action and action.action_type == ActionType.STRAIGHT:
            offset = float(action.params.get('distance', 0))
            previous = Pose(x=goal.x+offset*math.cos(goal.theta), y=goal.y+offset*math.sin(goal.theta), theta=goal.theta)
    result = {'sources': sources, 'paths': paths, 'version': version}
    if full_path:
        result['graph'] = graph  # 내부 예약 계산용. 작업 JSON에는 그래프 전체를 복사하지 않는다.
        result['path_order_nodes'] = path_orders
    return order.model_copy(update={'nodes': nodes}), result
