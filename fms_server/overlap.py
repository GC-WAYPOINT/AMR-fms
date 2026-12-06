"""FR-S-12 겹침 판정 (설계서 그림 6.28, FN-15 Metrics.on_tick).

200ms 마다 같은 맵에 있는 모든 로봇 쌍의 점유 원이 겹치는지(중심 거리 < rᵢ + rⱼ) 판정한다. 겹침은 FMS 가 보고받은
위치로 계산한 "충돌로 간주되는 접근"이고, 로봇 클라이언트가 따로 보고하는 COLLISION 과 함께 기록해 트래픽 제어
효과를 비교한다 (MT-03).

- 점유 반지름 r = 차체 외접원 반지름 hypot(width, length)/2. 점유 존 판정(`traffic.radius`)의 위치 여유 0.1 m 는
  넣지 않는다 — 여유까지 넣으면 정상 근접 통과도 겹침이 되어 지표가 부풀려진다.
- 새 겹침(직전 판정에서는 아니던 쌍)만 `traffic.overlap` 이벤트(L-04 OVERLAP, warning)로 남긴다. 겹침이 풀리면
  `traffic.overlap_end` 로 지속 시간·최소 거리를 남긴다 (같은 접근이 200ms 마다 반복 기록되지 않게).
- 신선한(ONLINE·LOCALIZED) 로봇만, 같은 맵(map_id = 맵 uid)끼리만 비교한다.
- 리포 규칙(새 주기 로직에 스레드를 만들지 않는다)과 1초 배정 루프로는 200ms 를 맞출 수 없어, 로봇 State 수신
  (`Fleet` 리스너, paho 스레드)마다 판정하되 직전 판정에서 200ms 가 지났을 때만 한다. 위치가 바뀌는 것은 State
  수신 때뿐이라 판정 주기는 min(200ms, 보고 주기)가 된다. 판정은 로봇 쌍 거리 계산과 이벤트 큐 넣기뿐이라 짧다.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from typing import Callable, Optional

from common.schemas import LocalizationState
from fms_server.fleet import RobotLiveness

log = logging.getLogger(__name__)

PERIOD_S = 0.2


def occupancy_radius(state) -> float:
    return math.hypot(state.width, state.length) / 2


class OverlapMonitor:
    def __init__(self, fleet, record: Optional[Callable] = None, *, registry=None, period: float = PERIOD_S,
                 clock: Callable[[], float] = time.time):
        self.fleet, self.record, self.registry, self.period, self._clock = fleet, record, registry, period, clock
        self.active: dict[tuple[str, str], dict] = {}   # 지금 겹친 쌍 -> {since, min, map, x, y}
        self.total = 0                                  # 서버 시작 뒤 새 겹침 수
        self._last = -1e9
        self._lock = threading.Lock()
        self._unsubscribe = None

    def _robots(self):
        out = []
        for r in self.fleet.all():
            s = r.state
            if (s is None or not s.map_id or s.localization != LocalizationState.LOCALIZED
                    or r.liveness(self.fleet.stale_after) != RobotLiveness.ONLINE):
                continue
            if self.registry is not None:
                assignment = self.registry.assignment_for(r.robot_id)
                if assignment is None:
                    continue
                store = self.registry.map_store(assignment.site_id)
                if (s.map_id != store.map_uid(assignment.map_id)
                        or s.map_version != store.active_version(assignment.map_id)):
                    continue
            out.append((r.robot_id, s))
        return out

    def tick(self, now: Optional[float] = None) -> list[dict]:
        """한 번 판정한다. 이번에 새로 생긴 겹침 목록을 돌려준다."""
        now = self._clock() if now is None else now
        robots = self._robots()
        seen, new = set(), []
        for i, (a, sa) in enumerate(robots):
            for b, sb in robots[i + 1:]:
                if (sa.map_id != sb.map_id or sa.map_version != sb.map_version
                        or (self.registry is not None and self._site(a) != self._site(b))):
                    continue
                distance = math.hypot(sa.pose.x - sb.pose.x, sa.pose.y - sb.pose.y)
                limit = occupancy_radius(sa) + occupancy_radius(sb)
                if distance >= limit:
                    continue
                pair = tuple(sorted((a, b)))
                seen.add(pair)
                entry = self.active.get(pair)
                if entry is None:
                    entry = self.active[pair] = {"since": now, "min": distance, "map": sa.map_id,
                                                 "x": round((sa.pose.x + sb.pose.x) / 2, 2),
                                                 "y": round((sa.pose.y + sb.pose.y) / 2, 2), "limit": limit}
                    self.total += 1
                    item = {"robots": list(pair), "distance": round(distance, 3), "limit": round(limit, 3),
                            "map_version": sa.map_version,
                            "map_uid": sa.map_id, "x": entry["x"], "y": entry["y"]}
                    new.append(item)
                    self._emit("traffic.overlap", "warning", site_id=self._site(a), **item)
                else:
                    entry["min"] = min(entry["min"], distance)
        for pair in [p for p in self.active if p not in seen]:
            entry = self.active.pop(pair)
            self._emit("traffic.overlap_end", "info", site_id=self._site(pair[0]), robots=list(pair), map_uid=entry["map"],
                       seconds=round(now - entry["since"], 2), min_distance=round(entry["min"], 3),
                       limit=round(entry["limit"], 3))
        return new

    def _site(self, robot_id):
        assignment = self.registry.assignment_for(robot_id) if self.registry is not None else None
        return assignment.site_id if assignment is not None else None

    def _emit(self, kind, severity, **data):
        if self.record is not None:
            try:
                self.record(kind, severity=severity, **data)
            except Exception:
                log.exception("겹침 이벤트 기록 실패")

    def snapshot(self) -> dict:
        return {"total": self.total,
                "active": [{"robots": list(p), "since": e["since"], "min_distance": round(e["min"], 3)}
                           for p, e in self.active.items()]}

    # -- State 수신마다 (최소 간격 period) ---------------------------------------

    def start(self) -> None:
        if self._unsubscribe is None:
            self._unsubscribe = self.fleet.add_listener(self._on_fleet_event)

    def _on_fleet_event(self, event) -> None:
        if event.kind not in ("state", "connection", "removed"):
            return
        now = self._clock()
        if not self._lock.acquire(blocking=False):
            return   # 다른 판정이 진행 중이다
        try:
            if now - self._last < self.period:
                return
            self._last = now
            self.tick(now)
        except Exception:
            log.exception("겹침 판정 실패")
        finally:
            self._lock.release()

    def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
