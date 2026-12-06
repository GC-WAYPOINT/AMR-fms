"""FR-S-06/07/08: 메모리 자원 시간표와 통행권 상태. 시각 만료는 해제 증거가 아니다.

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
    path_end: int | None = None
    group_id: str | None = None
    entry_seq: int | None = None
    exit_seq: int | None = None

    def __post_init__(self):
        numbers = (self.enter,self.exit,self.expected_enter,self.expected_exit)
        if (self.kind not in ('NODE','EDGE') or not self.resource or not self.conflict_key
                or not all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in numbers)
                or self.exit <= self.enter or self.expected_exit < self.expected_enter
                or not isinstance(self.sequence,int) or isinstance(self.sequence,bool) or self.sequence < 0
                or not isinstance(self.capacity,int) or isinstance(self.capacity,bool) or self.capacity < 1
                or len(self.geometry) not in (1,2)
                or any(v is not None and (not isinstance(v,int) or isinstance(v,bool) or v < -1)
                       for v in (self.path_end,self.entry_seq,self.exit_seq))
                or self.path_end is not None and self.path_end < self.sequence
                or self.entry_seq is not None and self.exit_seq is not None and self.exit_seq < self.entry_seq
                or self.group_id is not None and (not isinstance(self.group_id,str) or not self.group_id)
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
    lookahead_nodes: int = 0  # 0은 이전 전체 경로 사용권의 복원용이다. 새 작업은 기본 3이다.
    grant_end: int = -1
    held_slots: tuple[int, ...] = ()
    cleared_slots: tuple[int, ...] = ()
    last_progress: int = -1
    progress_timestamp: float = 0.
    reschedule_count: int = 0
    rescheduled_at: float = 0.
    grant_not_before: float = 0.
    progress_expected_at: float = 0.

    def __post_init__(self):
        positive(self.requested_at,'requested_at',zero=True)
        positive(self.start_at,'start_at',zero=True)
        positive(self.robot_radius,'robot_radius')
        if (not all(isinstance(x,str) and x for x in
                    (self.site_id,self.map_id,self.map_version,self.robot_id,self.order_id,self.job_id))
                or self.start_at < self.requested_at or not self.slots
                or not isinstance(self.released,bool)):
            raise ReservationError('예약 식별자·시각·허가 값이 올바르지 않습니다.')
        if (not isinstance(self.lookahead_nodes,int) or isinstance(self.lookahead_nodes,bool)
                or not 0 <= self.lookahead_nodes <= 5
                or any(not isinstance(v,int) or isinstance(v,bool) or v < -1 for v in (self.grant_end,self.last_progress))
                or self.last_progress > self.grant_end
                or any(not isinstance(i,int) or isinstance(i,bool) or not 0 <= i < len(self.slots)
                       for i in (*self.held_slots,*self.cleared_slots))
                or set(self.held_slots) & set(self.cleared_slots)):
            raise ReservationError('통행권 경계·자원 번호가 올바르지 않습니다.')
        if self.lookahead_nodes and (any(s.entry_seq is None or s.exit_seq is None for s in self.slots)
                                     or self.grant_end>=0 and not self.released):
            raise ReservationError('새 통행권에는 오더 자원 경계와 허가 의도가 필요합니다.')
        positive(self.progress_timestamp,'progress_timestamp',zero=True)
        positive(self.rescheduled_at,'rescheduled_at',zero=True)
        positive(self.grant_not_before,'grant_not_before',zero=True)
        positive(self.progress_expected_at,'예상 진행 시각',zero=True)
        if not isinstance(self.reschedule_count,int) or isinstance(self.reschedule_count,bool) or self.reschedule_count < 0:
            raise ReservationError('재계산 횟수가 올바르지 않습니다.')

    @property
    def held_indices(self):
        if not self.lookahead_nodes:
            return frozenset(range(len(self.slots))) if self.released else frozenset()
        return frozenset(self.held_slots)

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
        for key in ('held_slots','cleared_slots'):
            if key in values:
                values[key] = tuple(values[key])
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
    neighbours = {key:set() for key in nodes}
    for edge in graph.edges:
        neighbours[edge.from_node].add(edge.to_node)
        neighbours[edge.to_node].add(edge.from_node)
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

    # 표시된 통로 끝이 실제 분기점보다 안쪽일 수 있다. 양쪽의 첫 분기점과 그 바깥
    # 연결선까지 확보해야 상대가 출구를 점유해 서로 막히는 상황을 피할 수 있다.
    raw_edges = [s for s in slots if s.kind == 'EDGE']
    covered, grouped, index = set(), [], 0
    while index < len(edges):
        component = corridors.get(edges[index].edge_id)
        if component is None:
            index += 1
            continue
        keys, begin_index = {e.edge_id for e in component}, index
        while index+1 < len(edges) and edges[index+1].edge_id in keys:
            index += 1
        first,last = begin_index,index
        while first>0:
            first-=1
            if len(neighbours[path[first]]) != 2:
                first=max(0,first-1)
                break
        while last<len(edges)-1:
            last+=1
            if len(neighbours[path[last+1]]) != 2:
                last=min(len(edges)-1,last+1)
                break
        related = raw_edges[first:last+1]
        covered.update(range(first,last+1))
        begin, finish = min(s.enter for s in related), max(s.exit for s in related)
        expected_begin = min(s.expected_enter for s in related)
        expected_finish = max(s.expected_exit for s in related)
        group = 'corridor:'+','.join(sorted(keys))+f'@{begin_index}:{index}'
        for e in component:
            a, b = nodes[e.from_node], nodes[e.to_node]
            grouped.append(ResourceSlot('EDGE', e.edge_id, begin, finish, expected_begin, expected_finish,
                                        first, 1, 'edge:'+repr(tuple(sorted((e.from_node,e.to_node)))),
                                        ((a.x,a.y),(b.x,b.y)), path_end=last+1, group_id=group))
        for s in related:
            if s.resource not in keys:
                grouped.append(replace(s,enter=begin,exit=finish,expected_enter=expected_begin,
                                       expected_exit=expected_finish,sequence=first,path_end=last+1,group_id=group))
        index += 1
    slots = [s for s in slots if s.kind != 'EDGE' or s.sequence not in covered]
    slots.extend(grouped)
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

    @staticmethod
    def _merged(slots):
        """한 로봇의 같은 자원 안전 여유를 합쳐 용량을 중복 계산하지 않는다."""
        merged = []
        for slot in sorted(slots,key=lambda s:(s.conflict_key,s.enter)):
            if merged and merged[-1].conflict_key == slot.conflict_key and merged[-1].exit >= slot.enter:
                merged[-1] = replace(merged[-1],exit=max(merged[-1].exit,slot.exit))
            else:
                merged.append(slot)
        return merged

    def _shift(self, slots, existing, *, max_wait):
        shift = 0.
        for _ in range(len(existing)*len(slots)+1):
            blocked = [self._capacity_blocked(s,existing,shift) for s in slots]
            next_shift = max((s for s in blocked if s is not None),default=None)
            if next_shift is None:
                return shift
            shift = max(next_shift,math.nextafter(shift,math.inf))
            if shift > max_wait:
                raise ReservationError('예약 가능한 시간창을 대기 한도 안에서 찾지 못했습니다.')
        raise ReservationError('예약 시간창 탐색 한도를 넘었습니다.')

    def delay(self, order_id, seconds, *, now, max_wait=3600.):
        """실제 지연과 뒤 미허가 예약을 한 번에 반영한다. 확보한 사용권은 움직이지 않는다.

        지연 로봇의 보유 창은 시작을 보존하고 끝만 늘린다. 다른 보유 창은 고정하며,
        미허가 구간만 뒤로 민다. 한 계산이라도 실패하면 전체 시간표를 보존한다.
        """
        positive(seconds,'지연 시간')
        positive(now,'재계산 시각',zero=True)
        positive(max_wait,'대기 한도',zero=True)
        with self._lock:
            target = self._plans[order_id]
            scope = (target.site_id,target.map_id,target.map_version)
            plans = {p.order_id:p for p in self._plans.values()
                     if (p.site_id,p.map_id,p.map_version) == scope}
            held = target.held_indices
            slots = tuple(s if i in target.cleared_slots else replace(s,
                enter=s.enter if i in held else s.enter+seconds,
                exit=s.exit+seconds,
                expected_enter=s.expected_enter if i in held and (s.entry_seq is None or s.entry_seq <= target.last_progress)
                               else s.expected_enter+seconds,
                expected_exit=s.expected_exit+seconds) for i,s in enumerate(target.slots))
            plans[order_id] = replace(target,slots=slots,
                start_at=target.start_at if target.released else target.start_at+seconds,
                progress_expected_at=target.progress_expected_at+seconds if target.progress_expected_at else 0.)
            # 실제 사용권끼리 이미 충돌하면 철회하거나 덮어쓰지 않고 확장을 보류하게 한다.
            for plan in plans.values():
                own = self._merged(s for i,s in enumerate(plan.slots) if i in plan.held_indices)
                other = [s for p in plans.values() if p.order_id != plan.order_id
                         for s in self._merged(s for i,s in enumerate(p.slots) if i in p.held_indices)]
                if any(self._capacity_blocked(s,other,0.) is not None for s in own):
                    raise ReservationError('이미 확보한 사용권의 시간창 충돌을 확인해야 합니다.')
            scheduled = set()
            sequence = [order_id,*(p.order_id for p in sorted(plans.values(),
                        key=lambda p:(p.requested_at,p.order_id)) if p.order_id != order_id)]
            for key in sequence:
                plan = plans[key]
                free = {i for i in range(len(plan.slots))
                        if i not in plan.held_indices and i not in plan.cleared_slots}
                existing = [s for p in plans.values() if p.order_id != key
                            for s in self._merged(s for i,s in enumerate(p.slots)
                                if i not in p.cleared_slots and (p.order_id in scheduled or i in p.held_indices))]
                shift = self._shift([s for i,s in enumerate(plan.slots) if i in free],existing,max_wait=max_wait)
                if shift:
                    shifted = tuple(replace(s,enter=s.enter+shift,exit=s.exit+shift,
                        expected_enter=s.expected_enter+shift,expected_exit=s.expected_exit+shift)
                        if i in free else s for i,s in enumerate(plan.slots))
                    plan = replace(plan,slots=shifted,
                        start_at=plan.start_at if plan.released else plan.start_at+shift,
                        grant_not_before=max(plan.grant_not_before,now+shift) if plan.released else plan.grant_not_before)
                plans[key] = plan
                scheduled.add(key)
            changed = []
            for key,plan in plans.items():
                if plan != self._plans[key]:
                    changed.append(replace(plan,reschedule_count=plan.reschedule_count+1,rescheduled_at=now))
            self._plans.update((p.order_id,p) for p in changed)
            return tuple(changed)

    def rebase_waiting(self, site_id, map_id, map_version, *, now):
        """회피 후 미허가 시간표를 현재 시각부터 다시 배치한다. 실제 사용권은 보존한다."""
        positive(now,'재예약 시각',zero=True)
        with self._lock:
            original=dict(self._plans)
            waiting=[p for p in original.values() if (p.site_id,p.map_id,p.map_version)==(site_id,map_id,map_version)
                     and not p.released and not p.held_indices and not p.cleared_slots and p.last_progress==-1]
            try:
                for p in waiting:del self._plans[p.order_id]
                changed=[]
                for p in sorted(waiting,key=lambda p:(p.requested_at,p.order_id)):
                    slots=tuple(replace(s,enter=s.enter-p.start_at,exit=s.exit-p.start_at,
                        expected_enter=s.expected_enter-p.start_at,expected_exit=s.expected_exit-p.start_at) for s in p.slots)
                    new=self.reserve(site_id=p.site_id,map_id=p.map_id,map_version=p.map_version,
                        robot_id=p.robot_id,order_id=p.order_id,job_id=p.job_id,slots=slots,t0=now,
                        robot_radius=p.robot_radius,lookahead_nodes=p.lookahead_nodes)
                    new=replace(new,requested_at=p.requested_at,reschedule_count=p.reschedule_count+1,rescheduled_at=now)
                    self._plans[p.order_id]=new;changed.append(new)
                return tuple(changed)
            except Exception:
                self._plans=original
                raise

    def reserve(self, *, site_id, map_id, map_version, robot_id, order_id, job_id, slots, t0, max_wait=3600., robot_radius=.55,
                lookahead_nodes=0):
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
                live = (s for i,s in enumerate(plan.slots) if i not in plan.cleared_slots)
                for s in sorted(live, key=lambda s: (s.conflict_key, s.enter)):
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
                               robot_radius=robot_radius,lookahead_nodes=lookahead_nodes)
            self._plans[order_id] = plan
            return plan

    def restore(self, plan):
        with self._lock:
            self._plans[plan.order_id] = plan

    def mark_released(self, order_id):
        with self._lock:
            self._plans[order_id] = replace(self._plans[order_id], released=True)
            return self._plans[order_id]

    def grant(self, order_id, through, indices):
        """이미 보장한 통행권을 줄이지 않고 새 자원을 함께 확보한다."""
        with self._lock:
            plan = self._plans[order_id]
            if through < 0 or through < plan.grant_end or set(indices) & set(plan.cleared_slots):
                raise ReservationError('통행권을 축소하거나 해제한 자원을 다시 잡을 수 없습니다.')
            plan = replace(plan,released=True,grant_end=through,
                           held_slots=tuple(sorted(set(plan.held_slots) | set(indices))))
            self._plans[order_id] = plan
            return plan

    def progress(self, order_id, sequence, timestamp, cleared=(), *, expected_at=None):
        """호출자가 확인한 새 State의 진행·차체 이탈 증거만 저장한다."""
        with self._lock:
            plan = self._plans[order_id]
            if sequence < plan.last_progress or timestamp <= plan.progress_timestamp or not set(cleared) <= plan.held_indices:
                raise ReservationError('진행 보고가 오래됐거나 해제 증거가 올바르지 않습니다.')
            if expected_at is not None:
                positive(expected_at,'예상 진행 시각',zero=True)
            plan = replace(plan,last_progress=sequence,progress_timestamp=timestamp,
                           progress_expected_at=plan.progress_expected_at if expected_at is None else expected_at,
                           held_slots=tuple(i for i in plan.held_slots if i not in cleared),
                           cleared_slots=tuple(sorted(set(plan.cleared_slots) | set(cleared))))
            self._plans[order_id] = plan
            return plan

    def _existing(self, plan_filter, exclude_order):
        """같은 맵·버전의 다른 계획이 아직 쓰는 자원 시간창 (같은 계획의 겹친 창은 합친다)."""
        existing = []
        for plan in self._plans.values():
            if plan.order_id == exclude_order or not plan_filter(plan):
                continue
            merged = []
            live = (s for i,s in enumerate(plan.slots) if i not in plan.cleared_slots)
            for s in sorted(live, key=lambda s: (s.conflict_key, s.enter)):
                if merged and merged[-1].conflict_key == s.conflict_key and merged[-1].exit >= s.enter:
                    merged[-1] = replace(merged[-1], exit=max(merged[-1].exit, s.exit))
                else:
                    merged.append(s)
            existing.extend(merged)
        return existing

    def replan(self, order_id, now, *, threshold=2.):
        """FR-S-08 지연 재계산. 로봇이 다음 자원 진입 예정 시각보다 threshold 초 넘게 늦으면 뒤 예약을 미룬다.

        - 아직 허가하지 않은 뒤 자원(held·cleared 아님): 시간창 전체를 지연만큼 미루고, 다른 계획과 용량이
          겹치면 빈 시간까지 더 미룬다 (reserve 와 같은 탐색).
        - 허가했지만 아직 안 나간 자원: 창 시작(enter)은 그대로 두고 예상 시각과 이탈 시각을 미룬다 (실제 점유를 줄이지 않는다).
        - 이미 나간(cleared) 자원은 건드리지 않는다. 통행권 경계(grant_end)도 바꾸지 않는다.
        늦지 않았으면 None, 미뤘으면 (새 계획, 지연 초).
        """
        with self._lock:
            plan = self._plans.get(order_id)
            if plan is None or not plan.lookahead_nodes or not plan.released:
                return None
            # 아직 도착하지 않은 다음 노드 (현재 노드는 exit_seq == last_progress 라 빠진다)
            upcoming = [s for i,s in enumerate(plan.slots)
                        if i not in plan.cleared_slots and s.kind == 'NODE'
                        and s.exit_seq is not None and s.exit_seq > plan.last_progress]
            if not upcoming:
                return None
            nxt = min(upcoming, key=lambda s: s.expected_enter)
            delay = now - nxt.expected_enter
            if delay <= threshold:
                return None
            future = [i for i,s in enumerate(plan.slots)
                      if i not in plan.cleared_slots and i not in plan.held_slots]
            existing = self._existing(lambda p: (p.site_id,p.map_id,p.map_version)
                                      == (plan.site_id,plan.map_id,plan.map_version), order_id)
            shift = delay
            candidates = [plan.slots[i] for i in future]
            for _ in range(len(existing)*len(candidates)+1):
                blocked = [self._capacity_blocked(s, existing, shift) for s in candidates]
                next_shift = max((b for b in blocked if b is not None), default=None)
                if next_shift is None:
                    break
                shift = max(next_shift, math.nextafter(shift, math.inf))
            slots = list(plan.slots)
            for i in future:
                s = slots[i]
                slots[i] = replace(s, enter=s.enter+shift, exit=s.exit+shift,
                                   expected_enter=s.expected_enter+shift, expected_exit=s.expected_exit+shift)
            for i in plan.held_slots:
                s = slots[i]
                # 진입 예상 시각도 미뤄 다음 판정이 같은 지연을 다시 세지 않게 한다. 창 시작(enter)은 줄이지 않는다.
                slots[i] = replace(s, exit=s.exit+delay, expected_exit=s.expected_exit+delay,
                                   expected_enter=s.expected_enter+delay)
            plan = replace(plan, slots=tuple(slots))
            self._plans[order_id] = plan
            return plan, shift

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
                     expected_enter=s.expected_enter, expected_exit=s.expected_exit, released=i in p.held_indices,
                     overdue=s.exit < now,slot_index=i,entry_seq=s.entry_seq,exit_seq=s.exit_seq,
                     grant_end=p.grant_end,lookahead_nodes=p.lookahead_nodes,
                     reschedule_count=p.reschedule_count,rescheduled_at=p.rescheduled_at,
                     grant_not_before=p.grant_not_before)
                for p in self.plans() if p.site_id == site_id and p.map_id == map_id
                for i,s in enumerate(p.slots) if i not in p.cleared_slots
                and s.enter <= now+horizon_s and (s.exit >= now or p.start_at <= now)]
