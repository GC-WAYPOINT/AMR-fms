"""저장된 로드맵을 기존 FMS 작업 Order에 연결한다. 점유 존 허가는 traffic이 담당한다."""
from __future__ import annotations

import math

from common.schemas import ActionType, OrderNode, Pose
from fms_server.mapkit.roadmap import visible, walkable
from fms_server.planner import NoPathError, Planner
from fms_server.roadmaps import Edge, Node, RoadmapNotFound, RoadmapStore


def prepare(registry, job, order, map_id, state, edge_delays=None):
    """반환 sources는 확장 노드 번호→원래 명령 번호. 삽입 경유점은 진행률에 세지 않는다."""
    root = registry._sites_root.parent
    if not (root/'fms.db').is_file():
        return order, None
    store = registry.map_store(job.site_id)
    version = store.active_version(map_id)
    try:
        graph = RoadmapStore(root).load(map_id, version)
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
        key = f'__{name}'
        while key in poses:
            key += '_'
        graph.nodes.append(Node(node_id=key, x=pose.x, y=pose.y))
        poses[key] = graph.nodes[-1]
        graph.edges.append(Edge(edge_id=f'{key}-connector', from_node=key, to_node=target.node_id,
                                length=math.hypot(target.x-pose.x, target.y-pose.y), width=state.width))
        return key

    nodes, sources, paths = [], {}, []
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
        # 마지막 목적지·액션은 원래 노드를 유지한다. 도킹은 진입 시작점도 경유한다.
        intermediates = path[1:] if target is not goal else path[1:-1]
        for index, nid in enumerate(intermediates):
            n = poses[nid]
            nxt = poses[intermediates[index+1]] if index+1 < len(intermediates) else target
            heading = math.atan2(nxt.y-n.y, nxt.x-n.x) if math.hypot(nxt.x-n.x, nxt.y-n.y) > 1e-9 else target.theta
            seq = len(nodes)
            nodes.append(OrderNode(node_id=f'{order.order_id}-roadmap-{seq}', sequence_id=seq, released=True,
                                   position=Pose(x=n.x, y=n.y, theta=heading)))
        seq = len(nodes)
        nodes.append(original.model_copy(update={'sequence_id': seq}, deep=True))
        sources[seq] = original.sequence_id
        previous = target if target is not goal else goal
        if action and action.action_type == ActionType.STRAIGHT:
            offset = float(action.params.get('distance', 0))
            previous = Pose(x=goal.x+offset*math.cos(goal.theta), y=goal.y+offset*math.sin(goal.theta), theta=goal.theta)
    return order.model_copy(update={'nodes': nodes}), {'sources': sources, 'paths': paths, 'version': version}
