"""예약 전략과 기존 작업의 연결. #57은 경로 전체를 확보한 뒤 출발시킨다.

다음 2~3노드의 rolling 통행권은 #58, 지연 시간창 재계산은 #59다. 그 전에는
전체 경로의 실제 사용권을 완료·정지 증거까지 유지한다. 예측 시간 만료로 입장시키지 않는다.
"""
from __future__ import annotations

import json
import logging
import math
import time

from common.schemas import ActionType, RobotState, TimeWindow
from fms_server.reservations import Reservation, ReservationError, ReservationTable, ResourceSlot, path_slots

log = logging.getLogger('fms.reservations')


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
        path, dwell, headings = [], {}, {}
        for command, segment in zip(original.nodes, roadmap['paths'], strict=True):
            if path and path[-1] != segment[0]:
                raise ReservationError('연속 명령의 예약 경로가 연결되지 않았습니다.')
            path.extend(segment[1:] if path else segment)
            seq = len(path)-1
            dwell[seq] = dwell.get(seq, 0.) + (command.action.duration or 0. if command.action else 0.)
            headings[seq] = command.position.theta
        record = self.traffic.fleet.get(job.robot_id)
        speed = record.factsheet.max_speed if record and record.factsheet else 1.
        resources = path_slots(roadmap['graph'], path, speed=speed, robot_length=state.length,
                               safety_margin_sec=options['safety_margin_sec'], heading=state.pose.theta,
                               end_heading=original.nodes[-1].position.theta, dwell=dwell, forced_headings=headings)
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
                                           seq,1,'gate-segment:'+key,(a,b)))
            resources = (*resources,*extras)
        from fms_server.traffic import radius
        plan = self.table.reserve(site_id=job.site_id, map_id=job.traffic['map_id'],
                                  map_version=roadmap['version'], robot_id=job.robot_id,
                                  order_id=original.order_id, job_id=job.job_id, slots=resources,
                                  t0=time.time(), robot_radius=radius(state))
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
                # #57은 전체 경로 허가다. 기존 ZONE gate가 남은 오더까지 허가한 뒤에만 true다.
                row['released'] = row['admitted'] and bool(order.get('nodes')) and all(n['released'] for n in order['nodes'])
            except Exception:
                row['released'] = False
        return rows

    def _blocked_by(self, plan):
        traffic = self.traffic
        site = traffic.registry.get_site(plan.site_id)
        store = traffic.registry.map_store(plan.site_id)
        uid = store.map_uid(plan.map_id)
        # 아직 살아 있을 수 있는 다른 사용권과 물리 경로가 겹치면 예측 시간과 관계없이 기다린다.
        for other in self.table.plans():
            if (other.order_id == plan.order_id or not other.released
                    or (other.site_id,other.map_id) != (plan.site_id,plan.map_id)):
                continue
            if any(geometry_distance(a.geometry,b.geometry) <= plan.robot_radius+other.robot_radius
                   for a in plan.slots for b in other.slots):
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
            if any(geometry_distance(slot.geometry,point) <= plan.robot_radius+radius(state) for slot in plan.slots):
                return robot_id
        return None

    def allow(self, job):
        data = job.traffic.get('reservation')
        if data is None:
            return True
        if self.recovery_error:
            self.traffic.set_waiting(job, '예약 복원 확인 대기', phase='map')
            return False
        plan = next((p for p in self.table.plans() if p.order_id == job.order_id), None)
        if plan is None:
            self.traffic.set_waiting(job, '예약 복원 확인 대기', phase='map')
            return False
        if plan.released:
            return True
        blocker = self._blocked_by(plan)
        job.traffic.pop('blocked_by',None)
        if time.time() < plan.start_at or blocker is not None:
            if blocker:
                job.traffic['blocked_by'] = blocker
            self.traffic.set_waiting(job, '예약 시각·경로 확보 대기', phase='before_wait')
            return False
        plan = self.table.mark_released(plan.order_id)
        job.traffic['reservation'] = plan.snapshot()
        # 실제 허가를 발행하기 전에 사용권을 기존 작업 저장소에 기록한다.
        self.traffic.jobs.save(job)
        return True

    def reconcile(self, now=None):
        now = time.time() if now is None else now
        for plan in self.table.plans():
            try:
                job = self.traffic.jobs.get(plan.job_id)
            except Exception:
                continue  # 작업을 찾지 못해도 실제 퇴장 증거는 아니다.
            record = self.traffic.fleet.get(plan.robot_id)
            if not job.status.terminal or not self.traffic.fresh(record):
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

    def record_snapshot(self, now):
        if now-self.last_snapshot < 1. or not self.table.plans():
            return
        self.last_snapshot = now
        rows = []
        for plan in self.table.plans():
            for slot in plan.slots:
                rows.append(dict(ts=now,site_id=plan.site_id,map_id=plan.map_id,map_version=plan.map_version,
                                 resource=slot.resource,kind=slot.kind,robot_id=plan.robot_id,job_id=plan.job_id,
                                 enter=slot.enter,exit=slot.exit,released=plan.released))
        try:
            self.snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            with self.snapshot_path.open('a', encoding='utf-8') as output:
                output.write(''.join(json.dumps(row, ensure_ascii=False)+'\n' for row in rows))
        except OSError:
            log.exception('예약 관측 스냅샷 기록 실패: %s', self.snapshot_path)
