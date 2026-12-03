"""FR-S-05: FMS 로드맵 A*. 로봇의 개별 격자 A*/물리 주행은 변경하지 않는다."""
from __future__ import annotations

import heapq
import math
from collections.abc import Callable, Mapping

from fms_server.roadmaps import Edge, Roadmap, RoadmapError, RoadmapStore


class NoPathError(RoadmapError):
    pass


class Planner:
    def __init__(self, graph: Roadmap):
        # 작업 중 저장이 바뀌어도 이 계획은 입력 그래프의 스냅샷만 사용한다.
        self.graph = graph.model_copy(deep=True)
        self.nodes = {n.node_id: n for n in self.graph.nodes}

    def plan(self, map_id: str, start: str, goal: str,
             edge_cost: Callable[[Edge], float] | None = None, *, speed: float = 1.0,
             robot_width: float = 0.5, edge_delays: Mapping[str, float] | None = None) -> list[str]:
        """비용 단위는 초. 기본 = 길이/제한속도 + 예측 대기 초.

        사용자 비용 함수를 받으면 비용의 하한을 알 수 없어 A* 휴리스틱을 0으로 둔다.
        AI 모델 호출/실패 대체는 ai_adapter 담당이다. 여기에는 검증된 예측 스냅샷을 전달한다.
        """
        if map_id != self.graph.map_id:
            raise NoPathError('다른 맵의 그래프입니다.')
        if not math.isfinite(speed) or speed <= 0 or not math.isfinite(robot_width) or robot_width <= 0:
            raise RoadmapError('속도와 로봇 폭은 유한한 양수여야 합니다.')
        delays = dict(edge_delays or {})
        edge_ids = {e.edge_id for e in self.graph.edges}
        if delays.keys() - edge_ids:
            raise RoadmapError('혼잡 비용에 알 수 없는 엣지가 있습니다.')
        if any(not math.isfinite(v) or v < 0 for v in delays.values()):
            raise RoadmapError('혼잡 비용은 유한한 0 이상의 초여야 합니다.')
        start = self.graph.locations.get(start, start)
        goal = self.graph.locations.get(goal, goal)
        if start not in self.nodes or goal not in self.nodes:
            raise NoPathError('출발/도착 노드가 없습니다.')
        adjacency = {n: [] for n in self.nodes}
        for edge in self.graph.edges:
            if edge.width + 1e-9 < robot_width:
                continue
            cost = edge_cost(edge) if edge_cost else edge.length/min(speed, edge.speed_limit or speed) + delays.get(edge.edge_id, 0)
            if not math.isfinite(cost) or cost < 0:
                raise RoadmapError('엣지 비용은 유한한 0 이상의 초여야 합니다.')
            adjacency[edge.from_node].append((edge.to_node, cost))
            if edge.direction == 'BIDIRECTIONAL':
                adjacency[edge.to_node].append((edge.from_node, cost))

        def heuristic(node):
            a, b = self.nodes[node], self.nodes[goal]
            return 0 if edge_cost else math.hypot(a.x-b.x, a.y-b.y)/speed

        queue, best, parent = [(heuristic(start), 0.0, start)], {start: 0.0}, {}
        while queue:
            _, cost, current = heapq.heappop(queue)
            if cost > best[current]:
                continue
            if current == goal:
                path = [goal]
                while path[-1] != start:
                    path.append(parent[path[-1]])
                return list(reversed(path))
            for nxt, step in sorted(adjacency[current]):
                candidate = cost + step
                if candidate < best.get(nxt, math.inf):
                    best[nxt], parent[nxt] = candidate, current
                    heapq.heappush(queue, (candidate+heuristic(nxt), candidate, nxt))
        raise NoPathError('방향·폭 제한을 만족하는 경로가 없습니다.')


def load_planner(data_root, map_id, version) -> Planner:
    return Planner(RoadmapStore(data_root).load(map_id, version))
