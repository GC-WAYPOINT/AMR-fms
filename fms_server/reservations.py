"""FR-S-06: 메모리 자원 시간표. 시간창 만료는 실제 점유 해제의 증거가 아니다.

계획 계산/원자적 저장만 담당한다. 실제 허가·해제는 reservation_strategy가 새 State로 판단한다.
단위는 epoch 초이며 시간창은 [enter, exit)이다. SQL이나 별도 주기 스레드는 만들지 않는다.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from threading import RLock

from fms_server.roadmaps import Roadmap


class ReservationError(ValueError):
    pass


def positive(value, name, *, zero=False):
    if (not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
            or (value < 0 if zero else value <= 0)):
        raise ReservationError(f'{name} 값이 올바르지 않습니다.')
    return value


@dataclass(frozen=True)
class ResourceSlot:
    kind: str
    resource: str
    enter: float
    exit: float
    expected_enter: float
    expected_exit: float
    sequence: int
    capacity: int
    # 같은 두 끝점을 갖는 반대 방향 엣지와 단일 점유 통로 전체도 같은 자원으로 판정한다.
    conflict_key: str
    geometry: tuple[tuple[float, float], ...]

    def __post_init__(self):
        numbers = (self.enter,self.exit,self.expected_enter,self.expected_exit)
        if (self.kind not in ('NODE','EDGE') or not self.resource or not self.conflict_key
                or not all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in numbers)
                or self.exit <= self.enter or self.expected_exit < self.expected_enter
                or not isinstance(self.sequence,int) or isinstance(self.sequence,bool) or self.sequence < 0
                or not isinstance(self.capacity,int) or isinstance(self.capacity,bool) or self.capacity < 1
                or len(self.geometry) not in (1,2)
                or any(len(p) != 2 or not all(math.isfinite(x) for x in p) for p in self.geometry)):
            raise ReservationError('예약 자원·시간창·기하 정보가 올바르지 않습니다.')


@dataclass(frozen=True)
class Reservation:
    site_id: str
    map_id: str
    map_version: str
    robot_id: str
    order_id: str
    job_id: str
    requested_at: float
    start_at: float
    slots: tuple[ResourceSlot, ...]
    released: bool = False
    robot_radius: float = .55

    def __post_init__(self):
        positive(self.requested_at,'requested_at',zero=True)
        positive(self.start_at,'start_at',zero=True)
        positive(self.robot_radius,'robot_radius')
        if (not all(isinstance(x,str) and x for x in
                    (self.site_id,self.map_id,self.map_version,self.robot_id,self.order_id,self.job_id))
                or self.start_at < self.requested_at or not self.slots
                or not isinstance(self.released,bool)):
            raise ReservationError('예약 식별자·시각·허가 값이 올바르지 않습니다.')

    @property
    def delay(self):
        return self.start_at - self.requested_at

    def snapshot(self):
        return asdict(self)

    @classmethod
    def restore(cls, data):
        values = dict(data)
        values['slots'] = tuple(ResourceSlot(**{**s, 'geometry': tuple(tuple(p) for p in s['geometry'])})
                               for s in values['slots'])
        return cls(**values)


def path_slots(graph: Roadmap, path, *, speed, robot_length, safety_margin_sec=.5,
               heading=0., end_heading=None, turn_speed=1., dwell=None, forced_headings=None):
    """상대 시각의 노드·엣지 사용 목록. 회전/action 시간과 차체 길이 여유를 포함한다."""
    positive(speed, 'speed')
    positive(robot_length, 'robot_length')
    positive(safety_margin_sec, 'safety_margin_sec', zero=True)
    positive(turn_speed, 'turn_speed')
    if not path:
        raise ReservationError('예약할 노드 경로가 없습니다.')
    nodes = {n.node_id: n for n in graph.nodes}
    if any(n not in nodes for n in path):
        raise ReservationError('경로에 없는 노드가 있습니다.')
    dwell = dwell or {}
    for seq, duration in dwell.items():
        if not isinstance(seq, int) or not 0 <= seq < len(path):
            raise ReservationError('action 시간의 노드 번호가 올바르지 않습니다.')
        positive(duration, 'action 시간', zero=True)
    adjacent = {}
    for edge in graph.edges:
        adjacent.setdefault((edge.from_node, edge.to_node), []).append(edge)
        if edge.direction == 'BIDIRECTIONAL':
            adjacent.setdefault((edge.to_node, edge.from_node), []).append(edge)
    edges = []
    for a, b in zip(path, path[1:]):
        candidates = adjacent.get((a, b), [])
        if not candidates:
            raise ReservationError('경로의 엣지 연결·방향이 올바르지 않습니다.')
        edges.append(min(candidates, key=lambda e: (e.length / min(speed, e.speed_limit or speed), e.edge_id)))
    if not math.isfinite(heading) or (end_heading is not None and not math.isfinite(end_heading)):
        raise ReservationError('방향 값이 올바르지 않습니다.')

    # 단일 점유 엣지가 연속된 통로는 한 번에 확보한다. 분기가 연결된 경우도 보수적으로 묶는다.
    remaining = {e.edge_id: e for e in graph.edges if e.single_occupancy}
    corridors = {}
    while remaining:
        _, edge = remaining.popitem()
        component, ends = [edge], {edge.from_node, edge.to_node}
        while True:
            adjacent = [e for e in remaining.values() if e.from_node in ends or e.to_node in ends]
            if not adjacent:
                break
            for e in adjacent:
                component.append(remaining.pop(e.edge_id))
                ends.update((e.from_node, e.to_node))
        for e in component:
            corridors[e.edge_id] = component

    forced_headings = forced_headings or {}
    if any(not math.isfinite(a) for a in forced_headings.values()):
        raise ReservationError('명령 방향 값이 올바르지 않습니다.')
    slots, clock = [], 0.
    margin = robot_length / speed + safety_margin_sec
    for seq, key in enumerate(path):
        node = nodes[key]
        outgoing = (math.atan2(nodes[path[seq+1]].y-node.y, nodes[path[seq+1]].x-node.x)
                    if seq < len(edges) else end_heading if end_heading is not None else heading)
        turn = abs(math.atan2(math.sin(outgoing-heading), math.cos(outgoing-heading))) / turn_speed
        if seq in forced_headings:
            middle = forced_headings[seq]
            turn = (abs(math.atan2(math.sin(middle-heading), math.cos(middle-heading)))
                    + abs(math.atan2(math.sin(outgoing-middle), math.cos(outgoing-middle)))) / turn_speed
        duration = turn + dwell.get(seq, 0.)
        slots.append(ResourceSlot('NODE', key, clock-margin, clock+duration+margin,
                                  clock, clock+duration, seq, node.capacity, 'node:'+key, ((node.x, node.y),)))
        clock += duration
        if seq < len(edges):
            edge = edges[seq]
            velocity = min(speed, edge.speed_limit or speed)
            finish = clock + edge.length / velocity
            end = nodes[path[seq+1]]
            edge_margin = robot_length / velocity + safety_margin_sec
            resource_key = 'edge:' + repr(tuple(sorted((edge.from_node, edge.to_node))))
            slots.append(ResourceSlot('EDGE', edge.edge_id, clock-edge_margin, finish+edge_margin,
                                      clock, finish, seq, 1, resource_key, ((node.x, node.y), (end.x, end.y))))
            clock, heading = finish, outgoing

    # 경로상 통로의 첫 진입~마지막 이탈 동안 통로 전체 엣지를 예약한다.
    visited = set()
    for edge in edges:
        component = corridors.get(edge.edge_id)
        if component is None or edge.edge_id in visited:
            continue
        keys = {e.edge_id for e in component}
        visited.update(keys)
        related = [s for s in slots if s.kind == 'EDGE' and s.resource in keys]
        begin, finish = min(s.enter for s in related), max(s.exit for s in related)
        expected_begin = min(s.expected_enter for s in related)
        expected_finish = max(s.expected_exit for s in related)
        slots = [s for s in slots if not (s.kind == 'EDGE' and s.resource in keys)]
        for e in component:
            a, b = nodes[e.from_node], nodes[e.to_node]
            slots.append(ResourceSlot('EDGE', e.edge_id, begin, finish, expected_begin, expected_finish,
                                      min(s.sequence for s in related), 1,
                                      'edge:'+repr(tuple(sorted((e.from_node, e.to_node)))), ((a.x,a.y),(b.x,b.y))))
    return tuple(slots)


class ReservationTable:
    """시간표 전체를 원자적으로 예약한다. 호출 순서대로 선착순이며 TTL 해제는 하지 않는다."""
    def __init__(self):
        self._plans: dict[str, Reservation] = {}
        self._lock = RLock()

    @staticmethod
    def _capacity_blocked(candidate, existing, shift):
        start, end = candidate.enter+shift, candidate.exit+shift
        overlaps = [s for s in existing if s.conflict_key == candidate.conflict_key and s.enter < end and start < s.exit]
        if not overlaps:
            return None
        # 노드 capacity는 동시에 사용하는 로봇(예약) 수다. 같은 계획의 겹친 창은 reserve에서 합친다.
        for at in sorted({start, *(s.enter for s in overlaps if s.enter > start)}):
            active = [s for s in overlaps if s.enter <= at < s.exit]
            if len(active) >= candidate.capacity:
                return min(s.exit for s in active) - candidate.enter
        return None

    def reserve(self, *, site_id, map_id, map_version, robot_id, order_id, job_id, slots, t0, max_wait=3600., robot_radius=.55):
        positive(t0, 't0', zero=True)
        positive(max_wait, 'max_wait', zero=True)
        positive(robot_radius, 'robot_radius')
        if not slots or not all((site_id, map_id, map_version, robot_id, order_id, job_id)):
            raise ReservationError('예약 식별자와 자원이 필요합니다.')
        with self._lock:
            if order_id in self._plans:
                raise ReservationError('이미 예약된 오더입니다.')
            existing = []
            for plan in self._plans.values():
                if (plan.site_id, plan.map_id, plan.map_version) != (site_id, map_id, map_version):
                    continue
                # 같은 로봇이 한 자원을 여러 차례 쓰는 겹친 안전 여유는 중복 용량으로 세지 않는다.
                merged = []
                for s in sorted(plan.slots, key=lambda s: (s.conflict_key, s.enter)):
                    if merged and merged[-1].conflict_key == s.conflict_key and merged[-1].exit >= s.enter:
                        merged[-1] = replace(merged[-1], exit=max(merged[-1].exit, s.exit))
                    else:
                        merged.append(s)
                existing.extend(merged)
            shift = t0
            for _ in range(len(existing)*len(slots)+1):
                blocked = [self._capacity_blocked(s, existing, shift) for s in slots]
                next_shift = max((s for s in blocked if s is not None), default=None)
                if next_shift is None:
                    break
                shift = max(next_shift, math.nextafter(shift, math.inf))
                if shift-t0 > max_wait:
                    raise ReservationError('예약 가능한 시간창을 대기 한도 안에서 찾지 못했습니다.')
            else:
                raise ReservationError('예약 시간창 탐색 한도를 넘었습니다.')
            shifted = tuple(replace(s, enter=s.enter+shift, exit=s.exit+shift,
                                    expected_enter=s.expected_enter+shift, expected_exit=s.expected_exit+shift) for s in slots)
            plan = Reservation(site_id, map_id, map_version, robot_id, order_id, job_id, t0, shift, shifted,
                               robot_radius=robot_radius)
            self._plans[order_id] = plan
            return plan

    def restore(self, plan):
        with self._lock:
            self._plans[plan.order_id] = plan

    def mark_released(self, order_id):
        with self._lock:
            self._plans[order_id] = replace(self._plans[order_id], released=True)
            return self._plans[order_id]

    def release_all(self, order_id):
        """실제 퇴장·정지 증거 확인 후에만 호출한다. 시각 경과로 부르지 않는다."""
        with self._lock:
            self._plans.pop(order_id, None)

    def plans(self):
        with self._lock:
            return tuple(self._plans.values())

    def items(self, site_id, map_id, *, now, horizon_s=30.):
        positive(now, 'now', zero=True)
        positive(horizon_s, 'horizon_s')
        return [dict(resource=s.resource, kind=s.kind, robot_id=p.robot_id, job_id=p.job_id,
                     order_id=p.order_id, map_version=p.map_version, enter=s.enter, exit=s.exit,
                     expected_enter=s.expected_enter, expected_exit=s.expected_exit, released=p.released,
                     overdue=s.exit < now)
                for p in self.plans() if p.site_id == site_id and p.map_id == map_id
                for s in p.slots if s.enter <= now+horizon_s and (s.exit >= now or p.start_at <= now)]
