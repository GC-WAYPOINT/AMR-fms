"""FR-S-06/07/08: 예약·연속 통행권·지연 재계산. 새 State로만 허가·해제한다.

기본 lookahead는 3노드다. 이전 전체 경로 사용권도 축소하지 않고 복원한다.
지연은 남은 시간창에 반영하며 예측 시각만으로 실제 사용권을 해제하지 않는다.
"""
from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import replace

from common.schemas import ActionType, Order, RobotState, TimeWindow
from fms_server.reservations import Reservation, ReservationError, ReservationTable, ResourceSlot, path_slots

log = logging.getLogger('fms.reservations')

REPLAN_THRESHOLD_S = 2.0   # FR-S-08: 다음 자원 진입 예정보다 이만큼(초) 늦으면 뒤 예약을 미룬다


def geometry_distance(a, b):
    """점/선분 사이 최단 거리. 임시 연결선과 다른 ID의 겹친 물리 경로도 차단한다."""
    p, q = a[0], a[-1]
    r, s = b[0], b[-1]
    def point_segment(x, y, z):
        dx, dy = z[0]-y[0], z[1]-y[1]
        length = dx*dx+dy*dy
        t = min(1., max(0., ((x[0]-y[0])*dx+(x[1]-y[1])*dy)/length)) if length else 0.
        return math.hypot(x[0]-y[0]-t*dx, x[1]-y[1]-t*dy)
    dx, dy = q[0]-p[0], q[1]-p[1]
    ex, ey = s[0]-r[0], s[1]-r[1]
    determinant = dx*ey-dy*ex
    if abs(determinant) > 1e-12:
        rx, ry = r[0]-p[0], r[1]-p[1]
        t, u = (rx*ey-ry*ex)/determinant, (rx*dy-ry*dx)/determinant
        if 0 <= t <= 1 and 0 <= u <= 1:
            return 0.
    return min(point_segment(p,r,s), point_segment(q,r,s), point_segment(r,p,q), point_segment(s,p,q))


class ReservationStrategy:
    def __init__(self, traffic):
        self.traffic = traffic
        self.table = ReservationTable()
        self.recovered_at = time.time()
        self.last_snapshot = 0.
        self.recovery_error = False
        self.snapshot_path = traffic.path.parent / 'records' / 'reservations.jsonl'
        # 계획은 메모리에서 사용하고, 이미 발행했을 수 있는 사용권만 기존 작업 스냅샷에서 복원한다.
        for job in traffic.jobs.list():
            data = (job.traffic or {}).get('reservation')
            if data and not job.traffic.get('reservation_cleared'):
                try:
                    plan = Reservation.restore(data)
                    if plan.lookahead_nodes:
                        nodes = (job.order_snapshot or {}).get('nodes',[])
                        if (not nodes or plan.grant_end>=len(nodes)
                                or any(s.exit_seq>=len(nodes) for s in plan.slots)):
                            raise ReservationError('복원한 자원 경계가 오더와 다릅니다.')
                    self.table.restore(plan)
                    if job.status.value == 'pending' and plan.released and job.order_snapshot:
                        # 사용권 저장 직후/ASSIGNED 저장 직전의 중단도 발행 의도가 있던 작업이다.
                        # 새 작업으로 재배정하지 않고 같은 오더를 기존 복구 경로에서 이어 확인한다.
                        from datetime import datetime, timezone
                        from fms_server.task import JobStatus
                        job.status = JobStatus.ASSIGNED
                        job.dispatched_at = datetime.fromtimestamp(plan.requested_at,timezone.utc).isoformat()
                        self.traffic.jobs.save(job)
                except (ValueError, TypeError, KeyError):
                    self.recovery_error = True
                    log.exception('예약 복원 실패: %s — 예약 전략 신규 출발을 보류합니다.', job.job_id)

    def prepare(self, job, original, roadmap, state, options, order_nodes):
        if self.recovery_error:
            raise ReservationError('예약 복원 오류가 있어 신규 출발을 보류합니다.')
        if job.plan:
            raise ReservationError('현재 예약 전략은 단일 맵 작업을 지원합니다. 다층 작업은 ZONE을 사용하세요.')
        if any(n.action and n.action.action_type in (ActionType.DOCK, ActionType.PARK, ActionType.STRAIGHT)
               for n in original.nodes):
            raise ReservationError('고정 직선 도킹·주차 동작은 현재 ZONE 전략을 사용하세요.')
        if roadmap is None:
            raise ReservationError('RESERVATION에는 저장된 로드맵과 use_for_jobs=true가 필요합니다.')
        path, dwell, headings, graph_orders = [], {}, {}, []
        for command, segment, ids in zip(original.nodes,roadmap['paths'],roadmap['path_order_nodes'],strict=True):
            if path and path[-1] != segment[0]:
                raise ReservationError('연속 명령의 예약 경로가 연결되지 않았습니다.')
            offset = len(path)-1 if path else 0
            graph_orders.extend([] for _ in (segment[1:] if path else segment))
            path.extend(segment[1:] if path else segment)
            for index,node_id in enumerate(ids):
                if node_id is not None:
                    graph_orders[offset+index].append(node_id)
            seq = len(path)-1
            dwell[seq] = dwell.get(seq, 0.) + (command.action.duration or 0. if command.action else 0.)
            headings[seq] = command.position.theta
        record = self.traffic.fleet.get(job.robot_id)
        speed = record.factsheet.max_speed if record and record.factsheet else 1.
        resources = path_slots(roadmap['graph'], path, speed=speed, robot_length=state.length,
                               safety_margin_sec=options['safety_margin_sec'], heading=state.pose.theta,
                               end_heading=original.nodes[-1].position.theta, dwell=dwell, forced_headings=headings)
        order_sequence = {n.node_id:n.sequence_id for n in order_nodes}
        graph_bounds = [(min((order_sequence[n] for n in ids),default=-1),
                         max((order_sequence[n] for n in ids),default=-1)) for ids in graph_orders]
        mapped = []
        for slot in resources:
            end = slot.path_end if slot.path_end is not None else slot.sequence+(slot.kind=='EDGE')
            if slot.kind == 'NODE':
                entry,exit_seq = graph_bounds[slot.sequence]
            else:
                entry = (max(0,graph_bounds[slot.sequence][0]) if slot.group_id
                         else graph_bounds[slot.sequence][1]+1)
                exit_seq = graph_bounds[end][1]
            mapped.append(replace(slot,entry_seq=entry,exit_seq=exit_seq))
        resources = tuple(mapped)
        if job.traffic['crossings']:
            # 기존 gate가 추가한 우회 구간도 실제 경로다. 로드맵 밖 gate 연결선을 보호하지 않은 채
            # 그래프 경로만 예약하면 다른 오더의 보호 경로를 가로지를 수 있다.
            points = [(state.pose.x,state.pose.y), *((n.position.x,n.position.y) for n in order_nodes)]
            elapsed, heading = 0., state.pose.theta
            for a,b,n in zip(points,points[1:],order_nodes):
                direction = math.atan2(b[1]-a[1],b[0]-a[0]) if a != b else heading
                elapsed += abs(math.atan2(math.sin(direction-heading),math.cos(direction-heading)))
                elapsed += math.dist(a,b)/speed
                elapsed += abs(math.atan2(math.sin(n.position.theta-direction),math.cos(n.position.theta-direction)))
                elapsed += (n.action.duration or 0.) if n.action else 0.
                heading = n.position.theta
            finish = max(elapsed, max(s.expected_exit for s in resources))
            margin = state.length/speed+options['safety_margin_sec']
            extras = []
            for seq,(a,b) in enumerate(zip(points,points[1:])):
                key = repr(tuple(sorted((a,b))))
                extras.append(ResourceSlot('EDGE','gate-segment:'+key,-margin,finish+margin,0.,finish,
                                           seq,1,'gate-segment:'+key,(a,b),entry_seq=seq,exit_seq=seq))
            resources = (*resources,*extras)
        from fms_server.traffic import radius
        plan = self.table.reserve(site_id=job.site_id, map_id=job.traffic['map_id'],
                                  map_version=roadmap['version'], robot_id=job.robot_id,
                                  order_id=original.order_id, job_id=job.job_id, slots=resources,
                                  t0=time.time(), robot_radius=radius(state),lookahead_nodes=options['lookahead_nodes'])
        job.traffic['reservation'] = plan.snapshot()
        job.traffic['waiting'] = '예약 시각·경로 확보 대기'
        # 기존 계약의 참고 시간창만 채운다. 로봇은 이 시각이 아니라 released로 움직인다.
        last_enter = float('-inf')
        for node in order_nodes:
            matches = [s for s in plan.slots if s.kind == 'NODE' and s.expected_enter >= last_enter
                       and math.dist(s.geometry[0],(node.position.x,node.position.y)) <= .15]
            if matches:
                slot = min(matches,key=lambda s:(s.expected_enter,s.sequence))
                node.reserved_window = TimeWindow(enter=slot.enter,exit=slot.exit)
                last_enter = slot.expected_enter
        return plan

    def items(self, site_id, map_id, *, now, horizon_s=30.):
        rows = self.table.items(site_id,map_id,now=now,horizon_s=horizon_s)
        for row in rows:
            row['admitted'] = row['released']
            try:
                job = self.traffic.jobs.get(row['job_id'])
                order = job.order_snapshot or {}
                through = self.prefix(Order.model_validate(order))
                row['released'] = row['admitted'] and through >= 0 and (
                    row['entry_seq'] is not None and row['entry_seq'] <= through
                    if row['lookahead_nodes'] else all(n['released'] for n in order['nodes']))
            except Exception:
                row['released'] = False
        return rows

    def _blocked_by(self, plan, indices=None):
        traffic = self.traffic
        site = traffic.registry.get_site(plan.site_id)
        store = traffic.registry.map_store(plan.site_id)
        uid = store.map_uid(plan.map_id)
        needed = [s for i,s in enumerate(plan.slots) if indices is None or i in indices]
        # 아직 살아 있을 수 있는 다른 사용권과 물리 경로가 겹치면 예측 시간과 관계없이 기다린다.
        for other in self.table.plans():
            if (other.order_id == plan.order_id or not other.released
                    or (other.site_id,other.map_id) != (plan.site_id,plan.map_id)):
                continue
            if any(geometry_distance(a.geometry,b.geometry) <= plan.robot_radius+other.robot_radius
                   for a in needed for i,b in enumerate(other.slots) if i in other.held_indices):
                return other.robot_id
        records = {r.robot_id: r for r in traffic.fleet.all()}
        robot_ids = {a.robot_id for a in site.robots.values() if a.map_id == plan.map_id}
        robot_ids.update(r.robot_id for r in records.values() if r.state and r.state.map_id == uid)
        for robot_id in robot_ids - {plan.robot_id}:
            record = records.get(robot_id)
            if not traffic.fresh(record) or record.state.map_id != uid or record.state.map_version != plan.map_version:
                return robot_id
            state = record.state
            other_plan = next((p for p in self.table.plans() if p.robot_id == robot_id), None)
            if (state.order_id and other_plan is None) or (abs(state.velocity) > .01 and not (other_plan and other_plan.released)):
                return robot_id
            point = ((state.pose.x,state.pose.y),)
            from fms_server.traffic import radius
            if any(geometry_distance(slot.geometry,point) <= plan.robot_radius+radius(state) for slot in needed):
                return robot_id
        return None

    @staticmethod
    def prefix(order):
        return next((n.sequence_id-1 for n in order.nodes if not n.released),order.nodes[-1].sequence_id)

    def _plan(self, job):
        return next((p for p in self.table.plans() if p.order_id == job.order_id),None)

    @staticmethod
    def _needed(plan, through):
        return frozenset(i for i,s in enumerate(plan.slots)
                         if i not in plan.cleared_slots and s.entry_seq is not None and s.entry_seq <= through)

    def ready(self, job):
        data = job.traffic.get('reservation')
        if data is None:
            return True
        if self.recovery_error:
            self.traffic.set_waiting(job, '예약 복원 확인 대기', phase='map')
            return False
        plan = self._plan(job)
        if plan is None:
            self.traffic.set_waiting(job, '예약 복원 확인 대기', phase='map')
            return False
        if plan.released:
            return True
        blocker = self._blocked_by(plan,self._needed(plan,0) if plan.lookahead_nodes else None)
        job.traffic.pop('blocked_by',None)
        if time.time() < plan.start_at or blocker is not None:
            if blocker:
                job.traffic['blocked_by'] = blocker
            self.traffic.set_waiting(job, '예약 시각·경로 확보 대기', phase='before_wait')
            return False
        return True

    def limit(self, job, order, state, zone_through, *, clear_waiting=False):
        if not job.traffic.get('reservation'):
            return zone_through
        plan = self._plan(job)
        if plan is None or self.recovery_error:
            return self.prefix(order)
        if not plan.lookahead_nodes:
            if not plan.released:
                plan = self.table.mark_released(plan.order_id)
                job.traffic['reservation'] = plan.snapshot()
                self.traffic.jobs.save(job)
            return zone_through
        issued = self.prefix(order)
        base = max(issued,plan.grant_end)
        target = max(base,min(plan.last_progress+plan.lookahead_nodes,len(order.nodes)-1,zone_through))
        if job.traffic.get('reschedule_error') or time.time() < plan.grant_not_before:
            self.traffic.set_waiting(job,'예약 시간창 확보 대기',phase='at_wait')
            return base
        # 복원·재계산 대기가 끝나도 현재 오더의 새 진행 증거 없이 더 늘리지 않는다.
        if plan.released and (state.timestamp <= self.recovered_at or state.timestamp != plan.progress_timestamp
                              or state.order_id != plan.order_id or state.order_update_id < order.order_update_id):
            return base  # 새 증거 전에는 자원 대기 구간도 종료하지 않는다.
        granted,held,blocker = base,set(plan.held_indices),None
        for end in range(base+1,target+1):
            needed = self._needed(plan,end)
            blocker = self._blocked_by(plan,needed-held) if needed-held else None
            if blocker is not None:
                break
            held.update(needed)
            granted = end
        if blocker:
            job.traffic['blocked_by'] = blocker
            self.traffic.set_waiting(job,'예약 자원 확보 대기',phase='approach' if granted>plan.last_progress else 'at_wait')
        elif clear_waiting:
            # 존 허가와 자원 확보가 모두 된 뒤에만 대기 종료를 기록한다.
            # 매 State마다 존 단계에서 먼저 지우면 같은 자원 대기가 종료/시작으로 반복된다.
            self.traffic.set_waiting(job,None)
        if granted > plan.grant_end:
            plan = self.table.grant(plan.order_id,granted,held)
            job.traffic['reservation'] = plan.snapshot()
            # 허가 변경을 MQTT 발행 전에 저장한다. 응답 불명확 시에도 이 경계를 줄이지 않는다.
            self.traffic.jobs.save(job)
        return granted

    @staticmethod
    def _expected_at(plan, order, sequence):
        matches = [s for s in plan.slots if s.kind=='NODE' and s.entry_seq <= sequence <= s.exit_seq]
        if matches:
            return max(s.expected_exit for s in matches)
        # 기존 존 gate가 삽입한 오더 노드는 그래프 NODE가 없다. 양쪽 그래프 노드의
        # 시간과 실제 오더 꺾은선 거리로 도착 시각을 보간한다. gate도 지연 추적에서 빠뜨리지 않는다.
        previous = [s for s in plan.slots if s.kind=='NODE' and s.exit_seq < sequence]
        following = [s for s in plan.slots if s.kind=='NODE' and s.entry_seq > sequence]
        if not previous or not following:
            return 0.
        a = max(previous,key=lambda s:(s.exit_seq,s.expected_exit))
        b = min(following,key=lambda s:(s.entry_seq,s.expected_enter))
        points = [a.geometry[0],*((n.position.x,n.position.y) for n in order.nodes[a.exit_seq+1:b.entry_seq+1])]
        lengths = [math.dist(x,y) for x,y in zip(points,points[1:])]
        total = sum(lengths)
        fraction = sum(lengths[:sequence-a.exit_seq])/total if total else 0.
        return a.expected_exit+fraction*max(0.,b.expected_enter-a.expected_exit)

    @staticmethod
    def _delay_seconds(plan, order, state, sequence):
        """마지막 도착의 체류·회전 시간과 다음 구간 진행률에 맞춰 지연을 추정한다.

        예정된 action 시간이 끝나기 전에는 정상 체류를 지연으로 세지 않는다.
        노드 사이에서는 오더 구간에 투영한 진행률을 쓰며, 곡선 우회·감속의
        오차는 후속 새 State로 보완한다. 점유 해제 판정에는 이 추정을 쓰지 않는다.
        """
        current = [s for s in plan.slots if s.kind=='NODE'
                   and s.entry_seq <= sequence <= s.exit_seq]
        if not current and not plan.progress_expected_at:
            return 0.
        reference = max(plan.progress_expected_at,max((s.expected_exit for s in current),default=0.))
        next_slots = [s for s in plan.slots if s.kind=='NODE' and s.entry_seq > sequence]
        if next_slots:
            next_slot = min(next_slots,key=lambda s:(s.entry_seq,s.expected_enter))
            a = (order.nodes[sequence].position.x,order.nodes[sequence].position.y) if sequence>=0 else current[0].geometry[0]
            b = next_slot.geometry[0]
            dx,dy = b[0]-a[0],b[1]-a[1]
            length = dx*dx+dy*dy
            if length:
                fraction = min(1.,max(0.,((state.pose.x-a[0])*dx+(state.pose.y-a[1])*dy)/length))
                reference += fraction*max(0.,next_slot.expected_enter-reference)
        return max(0.,state.timestamp-reference)

    def _save_retimed(self, plans):
        # 같은 현장의 여러 작업이 함께 이동한다. 먼저 전부 갱신해야 첫 파일 저장에도
        # 모든 새 시간표가 담기고 재시작 때 이전/새 계획이 섞이지 않는다.
        jobs = []
        for plan in plans:
            job = self.traffic.jobs.get(plan.job_id)
            job.traffic['reservation'] = plan.snapshot()
            if job.order_snapshot:
                for node in job.order_snapshot['nodes']:
                    if node['released']:
                        continue  # 이미 발행한 노드의 참고 창도 바꾸지 않는다.
                    matches = [s for s in plan.slots if s.kind=='NODE'
                               and s.entry_seq is not None and s.exit_seq is not None
                               and s.entry_seq <= node['sequence_id'] <= s.exit_seq]
                    if matches:
                        slot = min(matches,key=lambda s:s.expected_enter)
                        node['reserved_window'] = {'enter':slot.enter,'exit':slot.exit}
            jobs.append(job)
        if jobs:
            # get()은 저장소의 동일 Job 객체를 돌려준다. 같은 현장의 모든 변경은
            # 이미 반영됐으므로 현장 JSON 전체를 한 번만 기록한다.
            self.traffic.jobs.save(jobs[0])

    def _advance(self, job, plan, record):
        if not plan.lookahead_nodes or not plan.released or not self.traffic.fresh(record) or not job.order_snapshot:
            return
        state = record.state
        order = Order.model_validate(job.order_snapshot)
        if (state.timestamp <= max(self.recovered_at,plan.progress_timestamp)
                or state.map_id != job.traffic['uid'] or state.map_version != plan.map_version
                or state.order_id != plan.order_id or state.order_update_id < order.order_update_id):
            return
        sequence = state.last_node_sequence_id
        by_sequence = {n.sequence_id:n for n in order.nodes}
        if sequence not in by_sequence or state.last_node_id != by_sequence[sequence].node_id:
            # 첫 노드 전에는 last_node가 이전 오더 값이다. 현재 오더의 잔여 노드
            # 전체가 일치할 때에만 '아직 도착 없음'으로 받아들이고 허가는 늘리지 않는다.
            expected = [(n.node_id,n.sequence_id,n.released) for n in order.nodes]
            observed = [(n.node_id,n.sequence_id,n.released) for n in state.node_states]
            if plan.last_progress!=-1 or observed!=expected:
                return
            sequence = -1
        if not plan.last_progress <= sequence <= self.prefix(order):
            return
        point = ((state.pose.x,state.pose.y),)
        cleared,groups = set(),{}
        for i in plan.held_indices:
            slot = plan.slots[i]
            if slot.group_id:
                groups.setdefault(slot.group_id,[]).append(i)
            elif (slot.exit_seq is not None and sequence >= slot.exit_seq
                  and geometry_distance(slot.geometry,point)>plan.robot_radius+.1):
                cleared.add(i)
        for indices in groups.values():
            if all(plan.slots[i].exit_seq is not None and sequence>=plan.slots[i].exit_seq
                   and geometry_distance(plan.slots[i].geometry,point)>plan.robot_radius+.1 for i in indices):
                cleared.update(indices)
        changed = sequence>plan.last_progress or bool(cleared)
        expected_at = None
        if sequence != plan.last_progress or not plan.progress_expected_at:
            expected_at = self._expected_at(plan,order,sequence)
        plan = self.table.progress(plan.order_id,sequence,state.timestamp,cleared,expected_at=expected_at)
        delay = self._delay_seconds(plan,order,state,sequence)
        now = time.time()
        recalculate = (now >= job.traffic.get('reschedule_retry_at',0.) if job.traffic.get('reschedule_error')
                       else delay > .5 and now-plan.rescheduled_at >= 1.)
        if recalculate:
            try:
                plans = self.table.delay(plan.order_id,max(delay,1e-6),now=now)
                job.traffic.pop('reschedule_error',None)
                job.traffic.pop('reschedule_retry_at',None)
                updated = next((p for p in plans if p.order_id==plan.order_id),None)
                if updated is not None:
                    job.traffic['replans'] = job.traffic.get('replans',0)+1
                self._save_retimed(plans)
                if updated is not None and self.traffic.events is not None:
                    self.traffic.events.record('traffic.reservation_replanned', site_id=job.site_id,
                        robot_id=job.robot_id, job_id=job.job_id, severity='warning', shift_s=round(delay,2),
                        progress=updated.last_progress, grant_end=updated.grant_end)
            except ReservationError as exc:
                # 기존 사용권을 철회하지 않는다. 다음 유효 State에서 다시 계산하기
                # 전까지 추가 허가를 막되 이미 발행한 허가는 유지한다.
                job.traffic['reschedule_error'] = str(exc)
                job.traffic['reschedule_retry_at'] = now+1.
                job.traffic['reservation'] = plan.snapshot()
                self.traffic.jobs.save(job)
            return
        if changed:
            job.traffic['reservation'] = plan.snapshot()
            self.traffic.jobs.save(job)

    def reconcile(self, now=None):
        now = time.time() if now is None else now
        for original in self.table.plans():
            # 앞 작업의 재계산이 대기 작업도 옮겼을 수 있으므로 최신 계획을 읽는다.
            plan = next(p for p in self.table.plans() if p.order_id==original.order_id)
            try:
                job = self.traffic.jobs.get(plan.job_id)
            except Exception:
                continue  # 작업을 찾지 못해도 실제 퇴장 증거는 아니다.
            record = self.traffic.fleet.get(plan.robot_id)
            if not job.status.terminal:
                if job.status.value in ('assigned','working'):
                    if plan.lookahead_nodes:
                        self._advance(job,plan,record)
                    else:
                        self._replan(job,plan.order_id,now)
                continue
            if not self.traffic.fresh(record):
                continue
            state = record.state
            if (state.timestamp <= max(plan.requested_at,self.recovered_at)
                    or state.map_id != self.traffic.registry.map_store(plan.site_id).map_uid(plan.map_id)
                    or state.map_version != plan.map_version or state.order_id is not None
                    or abs(state.velocity) >= .01 or state.state not in (RobotState.IDLE,RobotState.CHARGING)):
                continue
            self.table.release_all(plan.order_id)
            job.traffic['reservation_cleared'] = True
            self.traffic.jobs.save(job)
        self.record_snapshot(now)

    def _replan(self, job, order_id, now):
        """FR-S-08: 예약보다 늦은 로봇의 뒤 예약을 다시 계산한다. 통행권 범위는 그대로(늘리지 않는다)."""
        try:
            result = self.table.replan(order_id, now, threshold=REPLAN_THRESHOLD_S)
        except ReservationError:
            log.exception('지연 재계산 실패: %s', order_id)
            return
        if result is None:
            return
        plan, shift = result
        job.traffic['reservation'] = plan.snapshot()
        job.traffic['replans'] = job.traffic.get('replans', 0) + 1
        self.traffic.jobs.save(job)
        if self.traffic.events is not None:
            self.traffic.events.record('traffic.reservation_replanned', site_id=plan.site_id, robot_id=plan.robot_id,
                                       job_id=plan.job_id, severity='warning', shift_s=round(shift,2),
                                       progress=plan.last_progress, grant_end=plan.grant_end)

    def record_snapshot(self, now):
        if now-self.last_snapshot < 1. or not self.table.plans():
            return
        self.last_snapshot = now
        rows = []
        for plan in self.table.plans():
            for i,slot in enumerate(plan.slots):
                if i in plan.cleared_slots:
                    continue
                rows.append(dict(ts=now,site_id=plan.site_id,map_id=plan.map_id,map_version=plan.map_version,
                                 resource=slot.resource,kind=slot.kind,robot_id=plan.robot_id,job_id=plan.job_id,
                                 enter=slot.enter,exit=slot.exit,released=i in plan.held_indices,
                                 grant_end=plan.grant_end,entry_seq=slot.entry_seq,exit_seq=slot.exit_seq,
                                 reschedule_count=plan.reschedule_count,rescheduled_at=plan.rescheduled_at,
                                 grant_not_before=plan.grant_not_before))
        try:
            self.snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            with self.snapshot_path.open('a', encoding='utf-8') as output:
                output.write(''.join(json.dumps(row, ensure_ascii=False)+'\n' for row in rows))
        except OSError:
            log.exception('예약 관측 스냅샷 기록 실패: %s', self.snapshot_path)
