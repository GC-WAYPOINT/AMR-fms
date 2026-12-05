"""로봇 State를 10초 창으로 집계해 AI-3 점검 후보 알림을 만든다."""
from __future__ import annotations

from collections import deque
import math
import time

from common.schemas import BusySubState


class AnomalyMonitor:
    def __init__(self, fleet, registry, ai, alerts, *, enabled: bool = True, clock=time.time) -> None:
        self.fleet, self.registry, self.ai, self.alerts = fleet, registry, ai, alerts
        self.enabled, self.clock = enabled, clock
        self._raw: dict[str, deque[dict]] = {}
        self._windows: dict[str, deque[dict]] = {}
        self._stopped_since: dict[str, float] = {}
        self._streak: dict[str, int] = {}

    def tick(self) -> None:
        if not self.enabled:
            return
        now = self.clock()
        active = set()
        for record in self.fleet.all():
            state = record.state
            if state is None:
                continue
            robot_id = record.robot_id
            active.add(robot_id)
            raw = self._raw.setdefault(robot_id, deque())
            raw.append({
                "t": now, "x": state.pose.x, "y": state.pose.y,
                "v": abs(state.velocity), "soc": state.battery.charge,
                "loc": state.localization_score,
            })
            while raw and raw[0]["t"] < now - 10.0:
                raw.popleft()
            if state.velocity < 0.05:
                self._stopped_since.setdefault(robot_id, now)
            else:
                self._stopped_since.pop(robot_id, None)
            if len(raw) < 2:
                continue
            rows = list(raw)
            distances = [
                math.hypot(right["x"] - left["x"], right["y"] - left["y"])
                for left, right in zip(rows, rows[1:])
            ]
            gaps = [right["t"] - left["t"] for left, right in zip(rows, rows[1:])]
            duration = max(rows[-1]["t"] - rows[0]["t"], 1e-6)
            soc_slope = (rows[-1]["soc"] - rows[0]["soc"]) / duration * 60.0
            sample = {
                "v_mean": sum(row["v"] for row in rows) / len(rows),
                "v_cmd_ratio": min(1.0, sum(row["v"] for row in rows) / len(rows)),
                "disp_m": math.hypot(rows[-1]["x"] - rows[0]["x"], rows[-1]["y"] - rows[0]["y"]),
                "released_ahead": sum(1 for node in state.node_states if node.released),
                "waiting": int(state.sub_state == BusySubState.WAITING),
                "stop_s": max(0.0, now - self._stopped_since.get(robot_id, now)),
                "soc_slope": soc_slope,
                "pose_jump": max((step - rows[index]["v"] * gaps[index] for index, step in enumerate(distances)), default=0.0),
                "loc_score": min(row["loc"] for row in rows),
                "gap_s": max(gaps, default=0.0),
            }
            windows = self._windows.setdefault(robot_id, deque(maxlen=6))
            windows.append(sample)
            result = self.ai.anomaly_score(list(windows))
            self._streak[robot_id] = self._streak.get(robot_id, 0) + 1 if result.score >= 1.0 else 0
            key = f"anomaly:{robot_id}"
            assignment = self.registry.assignment_for(robot_id)
            site_id = assignment.site_id if assignment else None
            if self._streak[robot_id] >= 3:
                self.alerts.open(
                    "anomaly", key, f"로봇 {robot_id} 이상 점검 후보",
                    site_id=site_id, severity="warning", robot_id=robot_id,
                    score=result.score, reasons=list(result.reasons), source=result.source,
                )
            elif result.score < 1.0:
                self.alerts.resolve(key)
        for robot_id in set(self._raw) - active:
            self._raw.pop(robot_id, None)
            self._windows.pop(robot_id, None)
            self._streak.pop(robot_id, None)
