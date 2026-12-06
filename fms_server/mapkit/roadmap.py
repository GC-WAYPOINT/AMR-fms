"""FR-A-07: 주행 격자 골격화 → 교차점/끝점 → 가시선으로 단순화한 그래프 초안."""
from __future__ import annotations

import math
from collections import deque
from functools import lru_cache
from pathlib import Path

import numpy as np

from fms_server.roadmaps import Edge, Node, Roadmap, RoadmapError, components


def clearance(grid):
    """맵 밖도 벽으로 취급하는 정확한 유클리드 거리 변환(픽셀 중심 사이 거리)."""
    padded = np.pad(grid, 1)
    x = np.arange(padded.shape[1])[None, :]
    left = np.maximum.accumulate(np.where(~padded, x, -padded.shape[1]), axis=1)
    right = np.minimum.accumulate(np.where(~padded, x, 2*padded.shape[1])[:, ::-1], axis=1)[:, ::-1]
    data = np.minimum(x-left, right-x).astype(float)**2

    def transform(f):
        f = f.tolist()
        n = len(f)
        sites, bounds = [0] * n, [-math.inf] + [math.inf] * n
        k = 0
        for q in range(1, n):
            s = ((f[q] + q*q) - (f[sites[k]] + sites[k]*sites[k])) / (2*(q-sites[k]))
            while s <= bounds[k]:
                k -= 1
                s = ((f[q] + q*q) - (f[sites[k]] + sites[k]*sites[k])) / (2*(q-sites[k]))
            k += 1
            sites[k], bounds[k], bounds[k+1] = q, s, math.inf
        result, k = [0.0]*n, 0
        for q in range(n):
            while bounds[k+1] < q:
                k += 1
            result[q] = (q-sites[k])**2 + f[sites[k]]
        return result

    for x in range(data.shape[1]):
        data[:, x] = transform(data[:, x])
    # 반 픽셀을 빼서 벽 셀의 면까지 보수적으로 측정한다.
    return np.maximum(0, np.sqrt(data[1:-1, 1:-1]) - 0.5)


def walkable(model, robot_width):
    if model._grid is None and model.image_path.is_file():
        image = model.image_path.stat()
        return _cached_walkable(model.metadata.model_dump_json(), str(model.base_dir.resolve()),
                                image.st_mtime_ns, image.st_size, robot_width)
    return _walkable(model, robot_width)


@lru_cache(maxsize=2)
def _cached_walkable(metadata, base_dir, mtime, size, robot_width):
    from common.map_model import MapMetadata, MapModel
    free, distance = _walkable(MapModel(MapMetadata.model_validate_json(metadata), Path(base_dir)), robot_width)
    free.flags.writeable = distance.flags.writeable = False
    return free, distance


def _walkable(model, robot_width):
    raw = model.classify_grid() == 2
    res = model.metadata.resolution
    distance = clearance(raw)
    # 로봇 planner와 같은 원판 반폭 팽창. UNKNOWN/맵 밖은 막힌다.
    radius = math.ceil(robot_width / 2 / res)
    padded = np.pad(raw, radius)
    free = raw.copy()
    h, w = raw.shape
    for dy in range(-radius, radius+1):
        for dx in range(-radius, radius+1):
            if dx*dx + dy*dy <= radius*radius:
                free &= padded[radius+dy:radius+dy+h, radius+dx:radius+dx+w]
    return free, distance * res


def thin(free):
    """Zhang-Suen의 두 단계 삭제를 벡터화한다. 테두리는 항상 비주행 영역이다."""
    image = np.pad(free.astype(np.uint8), 1)
    while True:
        changed = False
        for step in (0, 1):
            p = [image[:-2, 1:-1], image[:-2, 2:], image[1:-1, 2:], image[2:, 2:],
                 image[2:, 1:-1], image[2:, :-2], image[1:-1, :-2], image[:-2, :-2]]
            count = sum(p)
            changes = sum((p[i] == 0) & (p[(i+1) % 8] == 1) for i in range(8))
            a, b = ((p[0]*p[2]*p[4], p[2]*p[4]*p[6]) if step == 0 else
                    (p[0]*p[2]*p[6], p[0]*p[4]*p[6]))
            remove = (image[1:-1, 1:-1] == 1) & (count >= 2) & (count <= 6) & (changes == 1) & (a == 0) & (b == 0)
            if remove.any():
                image[1:-1, 1:-1][remove] = 0
                changed = True
        if not changed:
            return image[1:-1, 1:-1].astype(bool)


def line_cells(a, b):
    """선분이 지나는 모든 셀. 모서리에 접하면 양쪽 셀도 검사한다."""
    x0, y0 = a
    x1, y1 = b
    dx, dy = x1-x0, y1-y0
    nx, ny = abs(dx), abs(dy)
    sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
    x, y, ix, iy = x0, y0, 0, 0
    yield x, y
    while ix < nx or iy < ny:
        left, right = (1+2*ix)*ny, (1+2*iy)*nx
        if left == right:
            yield x+sx, y
            yield x, y+sy
            x, y, ix, iy = x+sx, y+sy, ix+1, iy+1
        elif left < right:
            x, ix = x+sx, ix+1
        else:
            y, iy = y+sy, iy+1
        yield x, y


def visible(free, a, b):
    h, w = free.shape
    return all(0 <= x < w and 0 <= y < h and free[y, x] for x, y in line_cells(a, b))


def generate(model, map_id, version, locations=(), *, robot_width=0.5, max_edge_len=3.0):
    if not math.isfinite(max_edge_len) or max_edge_len < model.metadata.resolution*math.sqrt(2):
        raise RoadmapError('최대 엣지 길이는 대각 픽셀 간격 이상이어야 합니다.')
    if not math.isfinite(robot_width) or robot_width <= 0:
        raise RoadmapError('로봇 폭은 양수여야 합니다.')
    free, distance = walkable(model, robot_width)
    # 실제 제공 맵(예: empty_hall1 2400x1088)에서는 0.1m 수준의 보수적 격자에서 골격화한다.
    # 각 블록은 모두 주행 가능할 때만 열고, 모든 연결은 원래 해상도에서 다시 검사한다.
    res = model.metadata.resolution
    factor = min(max(1, math.ceil(0.1/res)), max(1, int(max_edge_len/(res*math.sqrt(2)))))
    h, w = free.shape
    coarse = np.pad(free, ((0, (-h) % factor), (0, (-w) % factor)))
    coarse = coarse.reshape(coarse.shape[0]//factor, factor, coarse.shape[1]//factor, factor).all(axis=(1, 3))
    skeleton = {(int(p[1])*factor+factor//2, int(p[0])*factor+factor//2) for p in np.argwhere(thin(coarse))}
    if not skeleton:
        raise RoadmapError('로봇이 통과할 수 있는 주행 영역이 없습니다.')

    def neighbours(p):
        x, y = p
        result = []
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                q = (x+dx*factor, y+dy*factor)
                if q == p or q not in skeleton:
                    continue
                # 직각 연결이 있으면 중복 대각선(삼각형)을 만들지 않는다.
                if dx and dy and ((x+dx*factor, y) in skeleton or (x, y+dy*factor) in skeleton):
                    continue
                if visible(free, p, q):
                    result.append(q)
        return sorted(result)

    adjacency = {p: neighbours(p) for p in sorted(skeleton)}
    anchors = {p for p, near in adjacency.items() if len(near) != 2}
    attachments, warnings = [], []
    for loc in sorted(locations, key=lambda l: l.name):
        start = model.world_to_pixel(loc.x, loc.y)
        if not visible(free, start, start):
            warnings.append(f'UNREACHABLE_LOCATION:{loc.name}')
            continue
        target = next((p for p in sorted(skeleton, key=lambda p: (math.dist(start, p), p))
                       if visible(free, start, p)), None)
        if target is not None:
            anchors.add(target)
            attachments.append((loc, list(line_cells(start, target))))
            continue
        queue, parent, target = deque([start]), {start: None}, None
        while queue:
            p = queue.popleft()
            if p in skeleton:
                target = p
                break
            x, y = p
            for q in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
                if q not in parent and visible(free, q, q):
                    parent[q] = p
                    queue.append(q)
        if target is None:
            warnings.append(f'UNREACHABLE_LOCATION:{loc.name}')
            continue
        anchors.add(target)
        path, p = [], target
        while p is not None:
            path.append(p)
            p = parent[p]
        attachments.append((loc, list(reversed(path))))
    # 끝점이 없는 순환 통로도 시작점을 하나 둬서 추적한다.
    unseen, groups = set(skeleton), []
    while unseen:
        group, todo = set(), [min(unseen)]
        while todo:
            p = todo.pop()
            if p in group:
                continue
            group.add(p)
            todo.extend(q for q in adjacency[p] if q not in group)
        unseen -= group
        groups.append(group)
        if not anchors.intersection(group):
            anchors.add(min(group))

    # 보수적 축소가 가느다란 연결부를 지웠으면 원본 격자로만 짧게 복원한다.
    # 실제로 분리된 방은 연결하지 않으며, 복원 실패는 아래 연결성 경고로 남긴다.
    bridges, bridge_degree = [], {}
    bridge_free = free & (2*distance >= robot_width)
    if factor > 1 and len(groups) > 1:
        connected = set(max(groups, key=len))
        pending = sorted((g for g in groups if not g.intersection(connected)), key=lambda g: (len(g), min(g)))
        limit = math.ceil(max_edge_len/res)
        while pending:
            failed = []
            for group in pending:
                seeds = sorted(p for p in group if bridge_free[p[1], p[0]])
                queue = deque((p, 0) for p in seeds)
                parent = {p: None for p in seeds}
                target = None
                while queue and target is None:
                    (x, y), steps = queue.popleft()
                    if steps >= limit:
                        continue
                    for q in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
                        qx, qy = q
                        if q in parent or not (0 <= qx < w and 0 <= qy < h and bridge_free[qy, qx]):
                            continue
                        parent[q] = (x, y)
                        if q in connected:
                            target = q
                            break
                        queue.append((q, steps+1))
                if target is None:
                    failed.append(group)
                    continue
                path, p = [], target
                while p is not None:
                    path.append(p)
                    p = parent[p]
                bridges.append(list(reversed(path)))
                anchors.update((path[0], path[-1]))
                for p in (path[0], path[-1]):
                    bridge_degree[p] = bridge_degree.get(p, 0)+1
                for p in path[1:-1]:
                    if p not in adjacency:
                        bridge_degree[p] = 2
                connected.update(group)
            if len(failed) == len(pending):
                break
            pending = failed

    nodes, edges, ids, visited = [], [], {}, set()
    res = model.metadata.resolution

    def node(p, kind=None):
        if p not in ids:
            ids[p] = f'n{len(nodes):05d}'
            x, y = model.pixel_to_world(*p)
            degree = len(adjacency.get(p, ())) + bridge_degree.get(p, 0)
            nodes.append(Node(node_id=ids[p], x=x, y=y,
                              node_type=kind or ('JUNCTION' if degree > 2 else 'PASS'), is_dead_end=degree <= 1))
        elif kind:
            nodes[int(ids[p][1:])].node_type = kind
        return ids[p]

    def connect(a, b):
        if a == b:
            return
        cells = list(line_cells(a, b))
        width = 2 * min(distance[y, x] for x, y in cells)
        edges.append(Edge(edge_id=f'e{len(edges):05d}', from_node=node(a), to_node=node(b),
                          length=math.dist(a, b)*res, width=width, single_occupancy=width < 2*robot_width))

    def chain(path, mask=free):
        # 가시선이 유지되고 최대 길이 안인 점까지만 묶는다. 꺾인 통로를 직선으로 자르지 않는다.
        i = 0
        while i < len(path)-1:
            j, best = i+1, i+1
            while j < len(path):
                if math.dist(path[i], path[j])*res > max_edge_len or not visible(mask, path[i], path[j]):
                    break
                if path[i] != path[j]:
                    best = j
                j += 1
            connect(path[i], path[best])
            i = best

    for a in sorted(anchors):
        node(a)
        for b in adjacency[a]:
            if frozenset((a, b)) in visited:
                continue
            path, previous, current = [a, b], a, b
            visited.add(frozenset((a, b)))
            while current not in anchors:
                nxt = next(q for q in adjacency[current] if q != previous)
                visited.add(frozenset((current, nxt)))
                path.append(nxt)
                previous, current = current, nxt
            chain(path)

    for path in bridges:
        chain(path, bridge_free)

    bindings = {}
    for loc, path in attachments:
        chain(path)
        bindings[loc.name] = node(path[0], {'charger': 'CHARGER', 'parking': 'PARKING'}.get(loc.type, 'WORK'))

    graph = Roadmap(map_id=map_id, map_version=version, robot_width=robot_width,
                    nodes=nodes, edges=edges, locations=bindings, warnings=warnings)
    count = len(components(graph))
    if count > 1:
        graph.warnings.append(f'DISCONNECTED_COMPONENTS:{count}')
    return graph


def check_roadmap(graph, model, locations=()):
    """FR-A-08 저장 전 검사: validate_geometry 와 같은 규칙을 첫 오류에서 멈추지 않고 모두 모은다.

    돌려주는 값: {ok, components, issues[{kind, message, node_id?, edge_id?, nodes?}]}. kind 는
    NODE_BLOCKED · EDGE_BLOCKED · EDGE_TOO_WIDE · ISOLATED · LOCATION_UNMAPPED · LOCATION_MOVED · LOCATION_STALE.
    locations 는 이 맵의 등록 목적지 (name, x, y) — 저장 API 의 매핑 검사와 같다.
    """
    issues = []
    free, distance = walkable(model, graph.robot_width)
    h, w = free.shape
    nodes = {n.node_id: model.world_to_pixel(n.x, n.y) for n in graph.nodes}
    for node_id, p in nodes.items():
        if not visible(free, p, p):
            issues.append({"kind": "NODE_BLOCKED", "node_id": node_id, "message": f"노드 {node_id} 가 주행 가능 영역 밖이다"})
    for edge in graph.edges:
        a, b = nodes[edge.from_node], nodes[edge.to_node]
        if not visible(free, a, b):
            issues.append({"kind": "EDGE_BLOCKED", "edge_id": edge.edge_id, "message": f"엣지 {edge.edge_id} 가 벽 또는 금지구역을 지난다"})
            continue
        measured = 2 * min(distance[y, x] for x, y in line_cells(a, b) if 0 <= x < w and 0 <= y < h)
        if edge.width > measured + 1e-6:
            issues.append({"kind": "EDGE_TOO_WIDE", "edge_id": edge.edge_id,
                           "message": f"엣지 {edge.edge_id} 폭 {edge.width:.2f} m 가 통로({measured:.2f} m)보다 크다"})
    groups = sorted(components(graph), key=len, reverse=True)
    for group in groups[1:]:
        issues.append({"kind": "ISOLATED", "nodes": sorted(group),
                       "message": f"본 그래프와 끊긴 노드 {len(group)}개: {', '.join(sorted(group)[:5])}{' …' if len(group) > 5 else ''}"})
    names = set()
    for name, x, y in locations:
        names.add(name)
        mapped = graph.locations.get(name)
        if mapped not in nodes:
            issues.append({"kind": "LOCATION_UNMAPPED", "message": f"목적지 {name} 에 연결된 노드가 없다"})
        elif nodes[mapped] != model.world_to_pixel(x, y):
            issues.append({"kind": "LOCATION_MOVED", "node_id": mapped,
                           "message": f"목적지 {name} 노드 {mapped} 가 목적지 위치와 다르다 (목적지 노드는 옮기지 않는다)"})
    for name in sorted(set(graph.locations) - names):
        issues.append({"kind": "LOCATION_STALE", "message": f"삭제되었거나 다른 맵의 목적지 매핑이 남아 있다: {name}"})
    return {"ok": not issues, "components": len(groups), "issues": issues}


def validate_geometry(graph, model):
    free, distance = walkable(model, graph.robot_width)
    nodes = {n.node_id: model.world_to_pixel(n.x, n.y) for n in graph.nodes}
    if not nodes or any(not visible(free, p, p) for p in nodes.values()):
        raise RoadmapError('노드는 로봇이 주행 가능한 영역 안에 있어야 합니다.')
    for edge in graph.edges:
        if not visible(free, nodes[edge.from_node], nodes[edge.to_node]):
            raise RoadmapError(f'엣지가 벽 또는 금지구역을 지납니다: {edge.edge_id}')
        measured = 2*min(distance[y, x] for x, y in line_cells(nodes[edge.from_node], nodes[edge.to_node]))
        if edge.width > measured + 1e-6:
            raise RoadmapError(f'엣지 폭이 실제 통로보다 큽니다: {edge.edge_id}')
    if len(components(graph)) != 1:
        raise RoadmapError('고립된 노드가 있습니다. 연결성을 보정한 뒤 저장하세요.')
    if any(w.startswith('UNREACHABLE_LOCATION:') for w in graph.warnings):
        raise RoadmapError('연결할 수 없는 목적지가 있습니다. 목적지 또는 그래프를 보정하세요.')
