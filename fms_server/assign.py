"""비용 기반 로봇 선택. 게시판 작업 하나에 대해 후보 로봇을 비용 순으로 줄 세운다.

전략(FR-S-04)은 현장 strategy_config.allocator: GREEDY(기본, 거리 순) / COST(5항 비용, `cost_rank`) / OPT(작업마다 고를 때는 COST, 사전 배정·재배치는 `allocator_opt` CP-SAT, FR-S-23).
전체 최적 할당(헝가리안)은 하지 않는다 — 작업은 우선순위 순으로 하나씩 고른다.
최종 가용성 검사는 `JobCoordinator.dispatch` 가 한다. 여기는 순서만 정한다.
"""
from __future__ import annotations

import math
from typing import Callable, Optional

FLOOR_PENALTY = 60.0       # 승강기 한 번 타는 비용을 주행 거리로 환산한 값 (m)
BATTERY_WEIGHT = 0.2       # 배터리 1 % 부족당 가산 (m)
UNREACHABLE = 1.0e6        # 거리 계산이 안 되는 후보는 뒤로 민다 (제외하지는 않는다 — 비교 격자가 거칠다)
AI_COST = Callable[[object, object, dict], tuple[float, Optional[str]]]


def _goal(job) -> Optional[dict]:
    return job.resolved_steps[0] if job.resolved_steps else None


_ACTIONS = {"wait": "WAIT", "docking": "DOCK", "parking": "PARK", "pickup": "PICK", "drop": "DROP"}


def _needed_actions(job) -> set:
    return {_ACTIONS[c.kind] for c in job.commands if getattr(c, "kind", None) in _ACTIONS}


def eligible(job, record, assignment, policy=None) -> Optional[str]:
    """이 로봇이 후보가 될 수 없는 이유 (될 수 있으면 None)."""
    if assignment is None or assignment.site_id != job.site_id:
        return "다른 현장 로봇"
    if not assignment.in_service:
        return "점검 중인 로봇"
    if job.robot_group and job.robot_group not in assignment.groups:
        return f"그룹 {job.robot_group} 로봇이 아니다"
    if not record.supports(_needed_actions(job)):
        return "이 작업의 액션을 지원하지 않는 로봇 (factsheet)"
    if (policy is not None and policy.get("enabled") and job.system != "charge" and record.state is not None
            and record.state.battery.charge < policy.get("min_job_charge", 0)):
        return f"배터리 {record.state.battery.charge:.0f}% — 작업 수락 기준 {policy['min_job_charge']}% 미만"
    return None


def rank_candidates(
    job,
    records,
    registry,
    elevators=None,
    policy=None,
    ai_cost: Optional[AI_COST] = None,
    weights=None,
    terms: Optional[dict] = None,
) -> tuple[list[str], Optional[str]]:
    """(가까운 순 robot_id 목록, 후보가 없을 때의 이유).

    terms 에 dict 를 주면 순위에 든 로봇마다 비용 항목(m 환산)을 채운다 — 배정 근거 기록 (FR-S-25):
    {robot_id: {"travel": 거리, "floor": 승강기 벌점, "battery": 배터리 가산, "wait": AI 대기 가산, "total": 합}}.

    같은 맵: 첫 목적지까지 `route.path_distances` 거리. 다른 층: 승강기 환승 수 × 벌점 + 승강장까지 거리.
    배터리가 낮을수록 가산. 동점은 로봇 ID.
    """
    from fms_server.charger_pool import map_model
    from fms_server.route import RouteError, _find_hops, path_distances

    weights = weights or {}
    floor_penalty = float(weights.get("floor_penalty", FLOOR_PENALTY))
    battery_weight = float(weights.get("battery_weight", BATTERY_WEIGHT))
    wait_weight = float(weights.get("wait_weight", 1.0))
    goal = _goal(job)
    reason = None
    candidates = []
    chargers = None
    if policy and policy.get("enabled") and policy.get("return_to_charger") and job.system != "charge":
        from fms_server import charger_pool
        chargers = charger_pool.chargers(registry, job.site_id)
    for record in records:
        assignment = registry.assignment_for(record.robot_id)
        problem = eligible(job, record, assignment, policy)
        if not problem and chargers is not None and record.state is not None and not charger_pool.at_spot(
                chargers, assignment.map_id, record.state.pose.x, record.state.pose.y):
            problem = "충전소로 복귀 중 (충전소에 서 있을 때만 일반 작업을 받는다)"
        if problem:
            reason = problem
            continue
        candidates.append((record, assignment))
    if not candidates:
        return [], reason
    if goal is None:
        if terms is not None:
            for r, _ in candidates:
                terms[r.robot_id] = {"travel": 0.0, "floor": 0.0, "battery": 0.0, "wait": 0.0, "total": 0.0}
        return sorted(r.robot_id for r, _ in candidates), None

    store = registry.map_store(job.site_id)
    all_elevators = elevators.list(job.site_id) if elevators is not None else []
    costs: dict[str, float] = {}
    by_map: dict[str, list] = {}
    for record, assignment in candidates:
        by_map.setdefault(assignment.map_id, []).append(record)
    goal_xy = (goal["pose"]["x"], goal["pose"]["y"])
    pending_ai: list = []
    for map_id, group in by_map.items():
        robots_xy = [(r.state.pose.x, r.state.pose.y) for r in group]
        try:
            model = map_model(store, job.site_id, map_id)
        except Exception:
            model = None
        if map_id == goal["map_id"]:
            # 목적지에서 한 번만 탐색한다 (격자 거리는 대칭이다).
            distances = _safe(path_distances, model, goal_xy, robots_xy) if model is not None else None
            extra = 0.0
        else:
            try:
                hops = _find_hops(all_elevators, map_id, goal["map_id"])
            except RouteError:
                for r in group:
                    costs[r.robot_id] = UNREACHABLE * 2
                continue
            extra = floor_penalty * len(hops)
            # 이 층에서 다음 층으로 가는 승강기 중 가장 가까운 승강장까지.
            landings = []
            for e in all_elevators:
                if any(s.map_id == hops[0][0] for s in e.stops) and any(s.map_id == hops[0][1] for s in e.stops):
                    stop = next(s for s in e.stops if s.map_id == map_id)
                    try:
                        landings.append(elevators.geometry(job.site_id, stop).outside[:2])
                    except Exception:
                        pass
            distances = None
            if model is not None and landings:
                per_landing = [_safe(path_distances, model, xy, robots_xy) for xy in landings]
                per_landing = [d for d in per_landing if d is not None]
                if per_landing:
                    distances = [min(d[i] for d in per_landing) for i in range(len(group))]
        floors = 1 if map_id == goal["map_id"] else len(hops) + 1
        assignment_by_robot = {record.robot_id: assignment for record, assignment in candidates}
        for i, r in enumerate(group):
            d = distances[i] if distances is not None else math.hypot(
                r.state.pose.x - goal_xy[0], r.state.pose.y - goal_xy[1])
            if not math.isfinite(d):
                d = UNREACHABLE
            battery = battery_weight * (100.0 - r.state.battery.charge)
            base = d + extra + battery
            pending_ai.append((base, r.robot_id, r, assignment_by_robot[r.robot_id], d, extra, battery, floors))
    # AI 비용(대기 예측·작업 후 배터리)은 후보마다 교통 오더를 시험 준비해 비싸다. 기본 비용이 낮은 AI_COST_TOPK 대만
    # 계산하고 나머지는 그 뒤에 기본 비용 순으로 둔다 (큰 맵에서 배정 루프가 수십 초 락을 잡지 않게).
    pending_ai.sort(key=lambda item: (item[0], item[1]))
    tail = []
    for rank, (base, rid, r, assignment, d, extra, battery, floors) in enumerate(pending_ai):
        wait = 0.0
        if ai_cost is not None and rank < AI_COST_TOPK:
            adjustment, problem = ai_cost(r, assignment, {"plan_dist_m": max(0.0, d + extra), "floors": floors})
            if problem:
                reason = problem
                continue
            if math.isfinite(adjustment):
                wait = wait_weight * max(0.0, adjustment)
                base += wait
            costs[rid] = base
        elif ai_cost is not None:
            tail.append(rid)
        else:
            costs[rid] = base
        if terms is not None:
            terms[rid] = {"travel": round(d, 3), "floor": round(extra, 3), "battery": round(battery, 3),
                          "wait": round(wait, 3), "total": round(base, 3)}
    ranked = sorted(costs, key=lambda rid: (costs[rid], rid)) + tail
    return ranked, None if ranked else reason


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


# -- 전략 객체 (FR-S-04) ------------------------------------------------
# 설계서: 비용 = w₁·이동 시간 + w₂·대기 + w₃·배터리 페널티 + w₄·예측 혼잡 + w₅·납기 위험 (strategy_config w_* 가중치).
# GREEDY: 위 rank_candidates 그대로 (거리 + 승강기 + 배터리, 기본). COST: 아래 5항 비용. OPT: 비어 있는 로봇에 작업마다
# 고를 때는 COST 와 같고, 사전 배정·재배치 주기에서 CP-SAT 로 전체를 푼다 (task.JobCoordinator._opt_plan, FR-S-23).
# 해가 없으면 그 주기도 COST (설계서 TB-14 "OPT는 실패 시 COST 대체").

STRATEGIES = ("GREEDY", "COST", "OPT")
AI_COST_TOPK = 3           # AI 비용(교통 오더 시험 준비)을 계산할 기본 비용 상위 후보 수
ROBOT_SPEED = 0.5          # m/s, 이동 시간 근사 (missions.ROBOT_SPEED 와 같다)
SERVICE_SEC = 30.0         # 목적지에 먼저 가 있는 작업 하나당 대기 (초)
CONGESTION_RADIUS = 3.0    # 목적지 이 반경 안의 다른 로봇을 혼잡으로 센다 (m)
CONGESTION_SEC = 10.0      # 그 로봇 한 대당 혼잡 비용 (초)
DEFAULT_COST_WEIGHTS = {"w_travel": 1.0, "w_wait": 0.5, "w_battery": 0.8, "w_congestion": 0.6, "w_due": 1.2}


def resolve_strategy(name: Optional[str]) -> str:
    """작업마다 후보를 줄 세울 때 쓸 전략. 모르는 값은 GREEDY, OPT 는 COST (전체 최적화는 사전 배정 주기에서)."""
    name = (name or "GREEDY").upper()
    if name not in STRATEGIES:
        return "GREEDY"
    return "COST" if name == "OPT" else name


def cost_rank(job, records, terms: dict, *, weights=None, now: float, inbound: int = 0,
              others=(), ai_scale: float = 1.0) -> list[str]:
    """COST 전략: rank_candidates 가 채운 거리 항목(terms)으로 5항 비용을 계산해 다시 줄 세운다.

    - travel: (주행 거리 + 승강기 환산 거리) / ROBOT_SPEED (초)
    - wait: 목적지에 먼저 향하는 진행 중 작업 수 × SERVICE_SEC + ai_scale × AI 대기 가산 (초).
      ai_scale = 정책 use_ai_congestion 이면 congestion_lambda, 아니면 0 (FR-A-12)
    - battery: 100 - 충전량 (%p)
    - congestion: 목적지 CONGESTION_RADIUS 안 다른 로봇 수 × CONGESTION_SEC (초). others = [(robot_id, map_id, x, y)]
    - due: 마감이 있으면 도착 예상 시각이 마감을 넘는 초 (없으면 0)
    terms[robot_id] 를 위 항목·가중합(total)으로 바꾼다. 원래 거리(m)는 travel_m·floor_m 에 남긴다.
    """
    w = dict(DEFAULT_COST_WEIGHTS)
    w.update({k: float(v) for k, v in (weights or {}).items() if k in w and v is not None})
    goal = _goal(job)
    charge = {r.robot_id: r.state.battery.charge for r in records if r.state is not None}
    deadline = getattr(job, "deadline", None)
    if isinstance(deadline, str):
        from datetime import datetime
        try:
            deadline = datetime.fromisoformat(deadline.replace("Z", "+00:00")).timestamp()
        except ValueError:
            deadline = None
    costs = {}
    for rid, t in terms.items():
        travel_m, floor_m = float(t.get("travel", 0.0)), float(t.get("floor", 0.0))
        travel = (travel_m + floor_m) / ROBOT_SPEED
        wait = inbound * SERVICE_SEC + ai_scale * float(t.get("wait", 0.0))
        battery = 100.0 - charge.get(rid, 100.0)
        crowd = 0
        if goal is not None:
            gx, gy = goal["pose"]["x"], goal["pose"]["y"]
            crowd = sum(1 for oid, map_id, x, y in others
                        if oid != rid and map_id == goal["map_id"] and math.hypot(x - gx, y - gy) <= CONGESTION_RADIUS)
        congestion = crowd * CONGESTION_SEC
        due = max(0.0, now + travel + wait - deadline) if deadline is not None else 0.0
        total = (w["w_travel"] * travel + w["w_wait"] * wait + w["w_battery"] * battery
                 + w["w_congestion"] * congestion + w["w_due"] * due)
        terms[rid] = {"travel": round(travel, 3), "wait": round(wait, 3), "battery": round(battery, 3),
                      "congestion": round(congestion, 3), "due": round(due, 3), "total": round(total, 3),
                      "travel_m": round(travel_m, 3), "floor_m": round(floor_m, 3)}
        costs[rid] = total
    return sorted(costs, key=lambda rid: (costs[rid], rid))
