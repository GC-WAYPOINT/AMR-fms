"""OPT 할당 전략 — OR-Tools CP-SAT 롤링 최적화 (FR-S-23, 설계서 FN-23 · 6.2-27 그림 6.32).

대기 작업과 로봇(지금 작업이 끝나는 위치·시각)을 받아 로봇별 작업 순서를 푼다.
목적 = Σ 완료 시각 + LATE_PENALTY × Σ 납기 지연 + UNASSIGNED_PENALTY × 못 맡긴 작업 수.
작업 수는 최대 MAX_JOBS, 로봇당 MAX_PER_ROBOT 건으로 잘라 제한 시간(기본 1초) 안에 풀리게 한다.
시간 안에 해가 없거나 ortools 가 설치돼 있지 않으면 None — 호출하는 쪽(JobCoordinator)이 그 주기를 COST 로 계산한다.

ortools 는 선택 의존성이다 (`pip install -r requirements-opt.txt`). 없으면 `available()` 이 False 이고 OPT 는 늘 COST 로 대체된다.
이 모듈은 코디네이터·저장소를 모른다. 시간 행렬은 호출하는 쪽이 초 단위로 만들어 넘긴다.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("fms.allocator_opt")

MAX_JOBS = 30            # 한 번에 푸는 대기 작업 수 (설계서 6.2-27)
MAX_PER_ROBOT = 3        # 로봇당 앞으로 맡을 작업 수
NEAREST_PER_ROBOT = 8    # 로봇마다 출발점에서 가까운 작업만 후보로 둔다 (모델 크기를 줄여 제한 시간 안에 풀리게, 가정)
LATE_PENALTY = 5         # 납기 지연 1초 = 완료 시각 5초 (가정)
UNASSIGNED_PENALTY = 3600   # 이번 계획에서 못 맡긴 작업 하나의 벌점 (초)
HORIZON = 24 * 3600      # 완료 시각 상한 (초)

try:   # 선택 의존성
    from ortools.sat.python import cp_model
except ImportError:   # pragma: no cover - 설치 여부에 따라
    cp_model = None


def available() -> bool:
    return cp_model is not None


@dataclass
class OptRobot:
    robot_id: str
    ready_s: float = 0.0          # 지금 작업이 끝날 때까지 (초). 비어 있으면 0


@dataclass
class OptJob:
    job_id: str
    duration_s: float = 0.0       # 첫 목적지 도착 뒤 작업을 끝내기까지 (초)
    due_s: Optional[float] = None   # 지금부터 납기까지 (초). 없으면 None
    robots: Optional[set] = None    # 맡을 수 있는 로봇 (None 이면 모두)


@dataclass
class Plan:
    sequences: dict = field(default_factory=dict)    # robot_id -> [job_id, ...] (순서대로)
    completion: dict = field(default_factory=dict)   # job_id -> 예상 완료 시각 (초, 지금 기준)
    late: dict = field(default_factory=dict)         # job_id -> 납기 지연 (초)
    objective: float = 0.0
    optimal: bool = False
    wall_s: float = 0.0

    def robot_of(self, job_id: str) -> Optional[str]:
        return next((rid for rid, seq in self.sequences.items() if job_id in seq), None)

    def first_jobs(self) -> dict:
        """robot_id -> 그 로봇의 다음 작업."""
        return {rid: seq[0] for rid, seq in self.sequences.items() if seq}


def solve(robots: list[OptRobot], jobs: list[OptJob], tmat: dict, limit_s: float = 1.0) -> Optional[Plan]:
    """CP-SAT 배정·순서 (설계서 FN-23). 시간 초과·해 없음·ortools 없음이면 None.

    tmat: {"start": {(robot_id, job_id): 초}, "between": {(job_id, job_id): 초}} — 로봇이 지금 작업을 끝낸 곳에서
    작업 첫 목적지까지, 앞 작업이 끝난 곳에서 다음 작업 첫 목적지까지의 이동 시간. 키가 없으면 그 이동은 불가
    (다른 층 등). jobs 는 이미 우선순위로 정렬돼 있다고 보고 앞의 MAX_JOBS 건만 푼다.
    """
    if cp_model is None or not robots or not jobs:
        return None
    jobs = jobs[:MAX_JOBS]
    start, between = tmat.get("start", {}), tmat.get("between", {})
    model = cp_model.CpModel()
    sec = lambda v: int(round(max(0.0, float(v))))   # noqa: E731 — 초 단위 정수
    done = {j.job_id: model.NewIntVar(0, HORIZON, f"c_{n}") for n, j in enumerate(jobs)}
    late = {j.job_id: model.NewIntVar(0, HORIZON, f"l_{n}") for n, j in enumerate(jobs)}
    taken = {j.job_id: [] for j in jobs}
    arcs_of: dict = {}
    for r_index, robot in enumerate(robots):
        mine = [j for j in jobs if (j.robots is None or robot.robot_id in j.robots)
                and (robot.robot_id, j.job_id) in start]
        mine = sorted(mine, key=lambda j: start[(robot.robot_id, j.job_id)])[:NEAREST_PER_ROBOT]
        if not mine:
            continue
        nodes = {j.job_id: k + 1 for k, j in enumerate(mine)}   # 0 = 출발(지금 작업 끝)
        arcs = [(0, 0, model.NewBoolVar(f"idle_{r_index}"))]    # 아무 작업도 안 맡음
        present = {}
        for j in mine:
            k = nodes[j.job_id]
            here = model.NewBoolVar(f"x_{r_index}_{k}")
            present[j.job_id] = here
            taken[j.job_id].append(here)
            arcs.append((k, k, here.Not()))                     # 안 맡으면 자기 고리
            first = model.NewBoolVar(f"s_{r_index}_{k}")
            arcs.append((0, k, first))
            arcs.append((k, 0, model.NewBoolVar(f"e_{r_index}_{k}")))
            model.Add(done[j.job_id] >= sec(robot.ready_s + start[(robot.robot_id, j.job_id)] + j.duration_s)
                      ).OnlyEnforceIf(first)
        for a in mine:
            for b in mine:
                if a.job_id == b.job_id or (a.job_id, b.job_id) not in between:
                    continue
                lit = model.NewBoolVar(f"a_{r_index}_{nodes[a.job_id]}_{nodes[b.job_id]}")
                arcs.append((nodes[a.job_id], nodes[b.job_id], lit))
                model.Add(done[b.job_id] >= done[a.job_id] + sec(between[(a.job_id, b.job_id)] + b.duration_s)
                          ).OnlyEnforceIf(lit)
        model.AddCircuit(arcs)
        model.Add(sum(present.values()) <= MAX_PER_ROBOT)
        arcs_of[robot.robot_id] = (nodes, present)
    assigned = {}
    for j in jobs:
        a = model.NewBoolVar(f"y_{j.job_id}")
        model.Add(sum(taken[j.job_id]) == a)   # 많아야 한 로봇
        assigned[j.job_id] = a
        if j.due_s is not None:
            model.Add(late[j.job_id] >= done[j.job_id] - sec(j.due_s)).OnlyEnforceIf(a)
        model.Add(done[j.job_id] == 0).OnlyEnforceIf(a.Not())
        model.Add(late[j.job_id] == 0).OnlyEnforceIf(a.Not())
    model.Minimize(sum(done.values()) + LATE_PENALTY * sum(late.values())
                   + UNASSIGNED_PENALTY * sum(1 - a for a in assigned.values()))
    # 시작 해: 아무에게도 안 맡김 (늘 가능한 해라 시간 안에 최소한 이것은 찾는다)
    for lits in taken.values():
        for lit in lits:
            model.AddHint(lit, 0)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(limit_s)
    solver.parameters.num_search_workers = 4
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        log.info("OPT 해 없음 (상태 %s, %.2fs)", solver.StatusName(status), solver.WallTime())
        return None
    plan = Plan(objective=solver.ObjectiveValue(), optimal=status == cp_model.OPTIMAL, wall_s=solver.WallTime())
    for robot_id, (nodes, present) in arcs_of.items():
        seq = [jid for jid, lit in present.items() if solver.Value(lit)]
        if seq:
            plan.sequences[robot_id] = sorted(seq, key=lambda jid: solver.Value(done[jid]))
    for j in jobs:
        if solver.Value(assigned[j.job_id]):
            plan.completion[j.job_id] = float(solver.Value(done[j.job_id]))
            plan.late[j.job_id] = float(solver.Value(late[j.job_id]))
    return plan
