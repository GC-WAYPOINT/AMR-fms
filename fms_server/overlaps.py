"""FR-S-12: 보고된 점유 원의 새 겹침을 기존 이벤트 저장소에 기록한다."""
import math
import threading
import time

from fms_server.fleet import RobotLiveness


class OverlapMonitor:
    def __init__(self, fleet, registry, events):
        self.fleet, self.registry, self.events = fleet, registry, events
        self._active = set()
        self._lock = threading.Lock()

    def tick(self):
        now = time.time()
        groups = {}
        for record in self.fleet.all():
            state = record.state
            if state is None or record.liveness(self.fleet.stale_after, now) != RobotLiveness.ONLINE:
                continue
            assignment = self.registry.assignment_for(record.robot_id)
            if assignment is None:
                continue
            store = self.registry.map_store(assignment.site_id)
            try:
                if (state.map_id != store.map_uid(assignment.map_id)
                        or state.map_version != store.active_version(assignment.map_id)):
                    continue
            except Exception:
                continue
            scope = (assignment.site_id, assignment.map_id, state.map_version)
            groups.setdefault(scope, []).append(state)
        active = set()
        with self._lock:
            for scope, states in groups.items():
                for i, a in enumerate(sorted(states, key=lambda s:s.robot_id)):
                    for b in sorted(states, key=lambda s:s.robot_id)[i+1:]:
                        distance = math.hypot(a.pose.x-b.pose.x, a.pose.y-b.pose.y)
                        radii = [math.hypot(s.length,s.width)/2 for s in (a,b)]
                        if distance >= sum(radii):
                            continue
                        pair = (*scope, a.robot_id, b.robot_id)
                        active.add(pair)
                        if pair not in self._active:
                            self.events.record('OVERLAP', site_id=scope[0], severity='error',
                                map_id=scope[1], map_version=scope[2], robots=[a.robot_id,b.robot_id],
                                positions=[s.pose.model_dump() for s in (a,b)],
                                radii=radii, distance=distance)
            self._active = active
