"""
작업 묶음 — 프리셋에서 명령과 좌표를 복사하고 MQTT Order로 실행한다.

단계: move(target), wait(duration, 직전 위치), docking(target, params), parking(target, params).
목적지는 같은 현장이어야 하고 여러 층이면 승강기로 이동한다(route.py). 게시판 작업(auto_assign)만 FMS 배정 대상이다.
상태: pending → assigned(로봇 예약/수신 대기) → working → success/failed.
실행 중 취소는 canceling으로 예약을 유지하고 새 로봇 상태로 취소를 확인한다.
수신 여부가 불명확한 작업은 자동 재게시하지 않는다 (중복 실행 방지).
JobStore는 sites/{site_id}/jobs.json에 스냅샷·상태를 저장한다.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import copy
import math
from functools import wraps
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

from common.schemas import (
    Action, ActionType, ActionStatus, Pose, LocalizationState,
    ConnectionState,
    ErrorLevel,
    InstantActionType,
    Order,
    OrderNode,
    RobotState,
    State,
)
from fms_server.fleet import Fleet, FleetEvent, RobotLiveness
from fms_server.locations import LocationError, LocationNotFound
from fms_server.mapkit.store import MapStoreError
from fms_server.mqtt_client import FmsMqttClient, send_instant
from fms_server.sites import SiteRegistry

log = logging.getLogger("fms.task")

JOBS_FILE = "jobs.json"
# 다층 작업 stage 오더를 보낸 뒤 로봇 State 에 order_id 가 보일 때까지 기다리는 시간.
# 로봇은 수신 즉시 State 를 보내지만, 큰 맵 경로계획 중 연결 지연까지 넉넉히 둔다.
ORDER_ACK_TIMEOUT = 60.0
# 호출 단계(탑승 전)에서 이만큼 기다리면 임대를 반납하고 다른 승강기로 다시 계획한다. 후보가 없으면 계속 기다린다.
ELEVATOR_WAIT_TIMEOUT = 120.0


class JobError(Exception):
    """요청이 잘못됨 (HTTP 422 급)."""


class RouteBlocked(JobError):
    """점유 존 경로를 만들 수 없음. robot_specific=False 면 어느 로봇을 보내도 같은 이유로 실패한다."""

    def __init__(self, message, robot_specific=True):
        super().__init__(message)
        self.robot_specific = robot_specific


DEADLOCK_RESOLVE_AFTER = 5.0     # FR-S-09: 교착이 이 시간(초) 이어지고 예약 회수로 안 풀리면 희생 로봇을 회피 노드로 보낸다
DEADLOCK_RESOLVE_COOLDOWN = 30.0  # 같은 순환을 다시 풀어 보기 전에 기다리는 시간(초)
DETOUR_WAIT_S = 8.0               # 회피 노드에서 머무는 시간(초). 순환의 다른 로봇이 지나갈 틈
DETOUR_CANDIDATES = 8             # 회피 노드 후보로 경로(존 통과)를 확인해 볼 가까운 주차 위치 수 (cleanroom2: 가까운 4곳이 모두 문 너머 동쪽 방이라 서쪽 주차에 못 닿았다)
ORDER_DEFER_MAX_S = 300.0     # 오더 분산: 혼잡 예측으로 작업을 미루는 최대 시간 (초)
_PROFILE_ALLOC = bool(os.environ.get("FMS_PROFILE_ALLOC"))   # 진단: 느린 배정 주기의 cProfile 을 로그로
SLOW_TICK_S = 2.0             # 배정 한 주기가 이보다 오래 걸리면 구간별 시간을 경고로 남긴다
# 연결 끊김(OFFLINE·LWT)을 장애로 확정하기 전 유예 (초). 브로커가 종료될 때 접속 중인 모든 로봇의 LWT 를 내보내고 FMS 자신도
# 곧 끊긴다 — 그 사이에 받은 끊김을 바로 장애로 보면 멀쩡한 로봇의 작업이 전부 실패·복제된다 (QA D-09).
# 유예 동안 FMS 의 브로커 연결이 끊겼거나 로봇 State 가 다시 오면 장애로 보지 않는다. 0 이면 바로 확정 (단위 시험).
LOST_CONFIRM_S = float(os.environ.get("FMS_LOST_CONFIRM_S", "1.5") or 0)
# 로봇 보고(fleet 이벤트)를 paho 스레드에서 바로 처리하지 않고 전용 스레드로 넘긴다. paho 스레드가 코디네이터 락을 기다리면
# MQTT keepalive 를 못 보내 브로커가 FMS 를 끊는다 (2026-12-12 cleanroom2 에이징: 약 1분마다 "exceeded timeout").
# 0 이면 예전처럼 리스너에서 바로 처리한다 (단위 시험은 보고 직후 결과를 본다).
FLEET_EVENT_THREAD = os.environ.get("FMS_FLEET_EVENT_THREAD", "1") not in ("0", "false", "")
ROBOT_SPEED_M_S = 0.5       # 사전 배정 잠금(reassign_lock_sec)을 거리로 바꿀 때 쓰는 평균 속도 (assign.ROBOT_SPEED 와 같다)
ROUTE_RETRY_SECONDS = 30.0   # 경로를 못 만든 게시물은 맵이 바뀌지 않으면 이 시간 동안 자동 배정을 다시 시도하지 않는다


class JobNotFound(JobError):
    """job 을 못 찾음 (HTTP 404 급)."""


class JobDependencyError(JobError):
    """선행 작업이 없거나 이미 실패·취소 (HTTP 409, 설계서 ERR-4012)."""


class JobConflict(JobError):
    """지금 상태로는 할 수 없음 (HTTP 409 급)."""


class JobStatus(str, Enum):
    BLOCKED = "blocked"      # 선행 작업 대기 (FR-S-20). 배정하지 않고, 선행이 모두 success 면 pending 으로 푼다
    PENDING = "pending"
    PLANNED = "planned"      # 사전 배정 (FR-S-21): 작업 중인 로봇(planned_robot)이 끝나면 받는다. 오더는 아직 없다
    ASSIGNED = "assigned"
    WORKING = "working"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELING = "canceling"
    CANCELED = "canceled"

    @property
    def terminal(self) -> bool:
        return self in (JobStatus.SUCCESS, JobStatus.FAILED, JobStatus.CANCELED)


# 선행 작업이 최종 실패·취소됐을 때 후속(blocked) 작업 처리 (FR-S-20). 값은 fms.db strategy_config.on_predecessor_failed 와
# 같다. 설정 화면·API 는 운영 규칙(FR-A-23)에서 그 컬럼을 읽게 붙인다.
DEPENDENCY_HOLD, DEPENDENCY_CASCADE = "HOLD", "CASCADE_CANCEL"
DEPENDENCY_FAILURE_POLICY = DEPENDENCY_HOLD   # HOLD: blocked 로 두고 경고 이벤트(운영자 확인), CASCADE_CANCEL: 후속 작업도 취소


def dependency_policy(source, site_id: str) -> str:
    """현장 정책 (source 는 fn(site_id), 운영 규칙). 없거나 읽기 실패면 모듈 기본값."""
    if source is not None:
        try:
            value = source(site_id)
            if value is not None:
                return value
        except Exception:
            log.exception("선행 실패 정책 조회 실패 (%s) — 기본값 사용", site_id)
    return DEPENDENCY_FAILURE_POLICY


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_time(value, name: str = "시각") -> Optional[str]:
    """ISO 8601 문자열(또는 None)을 검증해 UTC ISO 로 돌려준다. 시간대가 없으면 UTC 로 본다."""
    if value is None or value == "":
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise JobError(f"{name} 은 ISO 8601 시각이어야 한다: {value!r}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _epoch(iso: Optional[str]) -> Optional[float]:
    return datetime.fromisoformat(iso).timestamp() if iso else None


def _check_seg(value: str, kind: str) -> None:
    if not value or "/" in value or "\\" in value or value in (".", "..") or value.startswith("."):
        raise JobError(f"허용되지 않는 {kind}: {value!r}")


# =============================================================================
# 명령
# =============================================================================

@dataclass
class MoveCommand:
    """named location 하나로 이동."""

    target: str  # location 이름 (site 스코프)

    kind: str = "move"

    def to_dict(self) -> dict:
        return {"type": "move", "target": self.target}


@dataclass
class ActionCommand:
    kind: str
    target: Optional[str] = None
    duration: float = 0.0
    params: dict = field(default_factory=dict)

    def to_dict(self):
        data = {"type": self.kind}
        if self.target is not None:
            data["target"] = self.target
        if self.kind in ("wait", "pickup", "drop"):
            data["duration"] = self.duration
            if self.params:
                data["params"] = dict(self.params)
        else:
            data["params"] = dict(self.params)
        return data


def _parse_command(entry: dict):
    kind = entry.get("type")
    target = entry.get("target")
    if kind not in ("move", "wait", "docking", "parking", "pickup", "drop"):
        raise JobError(f"알 수 없는 명령 type: {kind!r}")
    if kind != "wait" and (not isinstance(target, str) or not target.strip()):
        raise JobError(f"{kind} 명령에 target(location 이름)이 없다")
    if target is not None and (not isinstance(target, str) or not target.strip()):
        raise JobError("target은 비어 있지 않은 목적지 이름이어야 한다")
    if kind == "move":
        return MoveCommand(target=target)
    if kind in ("wait", "pickup", "drop"):
        duration = entry.get("duration")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
            raise JobError("대기 시간은 0보다 큰 유한한 초 단위 숫자여야 한다")
        if kind == "wait":
            return ActionCommand(kind, target, duration=float(duration))
        params = entry.get("params", {})
        if not isinstance(params, dict) or set(params) - {"payload_id"}:
            raise JobError("적재·하차 params에는 payload_id만 지정할 수 있다")
        if params and (not isinstance(params["payload_id"], str) or not params["payload_id"].strip()):
            raise JobError("payload_id는 비어 있지 않은 문자열이어야 한다")
        return ActionCommand(kind, target, duration=float(duration), params=dict(params))
    params = entry.get("params", {})
    if not isinstance(params, dict):
        raise JobError("도킹/주차 params는 객체여야 한다")
    for key, value in params.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(value):
            raise JobError(f"params.{key}는 유한한 숫자여야 한다")
    try:
        Action(action_id="validate", action_type=ActionType.DOCK if kind == "docking" else ActionType.PARK, params=params)
    except ValueError as exc:
        raise JobError(str(exc)) from None
    return ActionCommand(kind, target, params=copy.deepcopy(params))


def expand_docking_approach(registry):
    """도킹 명령 앞에 충전기의 진입 노드로 가는 move 를 끼운다.

    진입 노드는 충전기(chargers.json)가 직접 들고 있는 자리다(목적지가 아님). 로봇은 그 자리까지 move 로 와서
    충전기에 직선으로 밀착한다. 앞에 이미 그 충전소로 가는 move 가 있으면 더 넣지 않는다.
    끼운 move 는 target 이 충전소 이름이고, 좌표(resolved_steps)만 진입 노드다.
    resolved_steps 가 주어졌으면 같은 위치에 해당 단계를 끼워 명령과 길이를 맞춘다.
    """
    from fms_server.mapkit.chargers import approach_of

    def expand(site_id, parsed, resolved):
        locations = registry.location_store(site_id)
        out, steps = [], ([] if resolved else resolved)
        for i, command in enumerate(parsed):
            if isinstance(command, ActionCommand) and command.kind == "docking" and command.target:
                previous = out[-1] if out else None
                if not (isinstance(previous, MoveCommand) and previous.target == command.target):
                    try:
                        charger = locations.get(command.target)
                        entry = registry.map_store(site_id).charger_entry(charger.map_id, charger.name) \
                            if charger.type == "charger" else None
                    except (LocationError, LocationNotFound, MapStoreError, ValueError, OSError):
                        charger = entry = None
                    if entry is not None:
                        ax, ay, atheta, _ = approach_of(entry)
                        out.append(MoveCommand(target=command.target))
                        if resolved:
                            steps.append({"map_id": charger.map_id, "pose": {"x": ax, "y": ay, "theta": atheta}})
            out.append(command)
            if resolved:
                steps.append(resolved[i])
        return out, steps
    return expand


def resolve_steps(commands, site_id, registry):
    """작업 생성 시 목적지의 좌표·맵을 복사한다. wait는 직전 위치를 사용한다."""
    locations = registry.location_store(site_id)
    resolved = []
    previous = None
    for command in commands:
        if command.target:
            try:
                map_id, pose = locations.resolve_pose(command.target)
            except (LocationError, LocationNotFound) as exc:
                raise JobError(str(exc)) from None
            previous = (map_id, pose)
        elif previous is None:
            raise JobError("첫 대기 단계에는 목적지가 필요하다. 먼저 이동 단계를 추가하세요.")
        map_id, pose = previous
        resolved.append({"map_id": map_id, "pose": pose.model_dump()})
    return resolved  # 목적지가 여러 층이면 build_plan 이 승강기 단계를 끼운다


# =============================================================================
# Job
# =============================================================================

@dataclass
class Job:
    job_id: str
    site_id: str
    commands: list[MoveCommand | ActionCommand]
    status: JobStatus = JobStatus.PENDING
    robot_id: Optional[str] = None

    auto_assign: bool = False
    preset_name: Optional[str] = None
    resolved_steps: list[dict] = field(default_factory=list)
    order_snapshot: Optional[dict] = None
    traffic: dict = field(default_factory=dict)  # 대기·출구 삽입과 원래 명령의 대응
    ai_projection: dict = field(default_factory=dict)  # 배정 시 AI 표시값. 안전·교통 상태와 분리한다.

    # 다층 job: route.build_plan 결과. 비어 있으면 단일 Order(이전 방식).
    plan: list[dict] = field(default_factory=list)
    stage: int = 0
    stage_data: dict = field(default_factory=dict)  # 지금 stage 의 실행 상태 (stage 가 바뀌면 지운다)

    order_id: Optional[str] = None
    order_update_id: int = 0
    done_commands: int = 0        # 완료로 간주한 명령 수 (진행률 표시용)
    acknowledged: bool = False    # 로봇이 우리 order_id 를 한 번이라도 보고했나
    error: Optional[str] = None

    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    dispatched_at: Optional[str] = None

    # 운영 기능 (없던 필드는 from_dict 기본값으로 읽는다)
    priority: int = 0                    # 클수록 먼저 배정
    not_before: Optional[str] = None     # 이 시각(ISO) 전에는 배정하지 않는다
    deadline: Optional[str] = None       # 마감(ISO). 넘겨도 실패 처리하지 않고 이벤트만 남긴다
    deadline_missed: bool = False
    robot_group: Optional[str] = None    # 이 그룹 로봇에만 배정
    system: Optional[str] = None         # 시스템 작업: "charge" | "staging" | "evacuation" | "recover"
    retry_of: Optional[str] = None       # 재시도 원본 job_id
    depends_on: list[str] = field(default_factory=list)   # 선행 job_id (FR-S-20). 재시도하면 새 job_id 로 옮긴다
    external_id: Optional[str] = None    # 외부 주문 멱등 키
    external_hash: Optional[str] = None  # 그 키로 처음 받은 요청 본문의 해시 (같은 키·다른 본문 = 409, QA D-22)
    reroutes: int = 0                    # 막힌 통로 때문에 오더를 다시 만든 횟수 (order_id 접미사 -rN)
    resume_from: int = 0                 # 재경로 뒤 오더가 이어받는 첫 명령 번호 (앞 명령은 이미 끝났다)
    planned_robot: Optional[str] = None  # 사전 배정 로봇 (PLANNED 일 때, FR-S-21). robot_id(지정 로봇)와 따로 둔다
    planned_at: Optional[str] = None
    planned_cost: Optional[float] = None # 사전 배정 때 비용 (재배치 비교 기준)
    reassign_count: int = 0              # PLANNED 재배치 횟수 (정책 reassign_max, 기본 2)
    target_groups: dict = field(default_factory=dict)  # 명령 번호(str) -> 목적지 묶음 이름 (배정 때 칸을 고른다)

    def touch(self) -> None:
        self.updated_at = _now_iso()

    def to_dict(self) -> dict:
        return {
            "site_id": self.site_id,
            "commands": [c.to_dict() for c in self.commands],
            "status": self.status.value,
            "auto_assign": self.auto_assign, "preset_name": self.preset_name,
            "resolved_steps": self.resolved_steps, "order_snapshot": self.order_snapshot,
            "traffic": self.traffic, "ai_projection": self.ai_projection,
            "plan": self.plan, "stage": self.stage, "stage_data": self.stage_data,
            "robot_id": self.robot_id,
            "order_id": self.order_id,
            "order_update_id": self.order_update_id,
            "done_commands": self.done_commands,
            "acknowledged": self.acknowledged,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "dispatched_at": self.dispatched_at,
            "priority": self.priority, "not_before": self.not_before, "deadline": self.deadline,
            "deadline_missed": self.deadline_missed, "robot_group": self.robot_group,
            "system": self.system, "retry_of": self.retry_of, "external_id": self.external_id, "external_hash": self.external_hash,
            "depends_on": self.depends_on,
            "reroutes": self.reroutes, "resume_from": self.resume_from,
            "planned_robot": self.planned_robot, "planned_at": self.planned_at,
            "planned_cost": self.planned_cost, "reassign_count": self.reassign_count,
            "target_groups": self.target_groups,
        }

    @classmethod
    def from_dict(cls, job_id: str, data: dict) -> "Job":
        return cls(
            job_id=job_id,
            site_id=data["site_id"],
            commands=[_parse_command(e) for e in data.get("commands", [])],
            status=JobStatus(data.get("status", "pending")),
            auto_assign=data.get("auto_assign", False), preset_name=data.get("preset_name"),
            resolved_steps=data.get("resolved_steps", []), order_snapshot=data.get("order_snapshot"),
            traffic=data.get("traffic", {}), ai_projection=data.get("ai_projection", {}),
            plan=data.get("plan", []), stage=data.get("stage", 0), stage_data=data.get("stage_data", {}),
            robot_id=data.get("robot_id"),
            order_id=data.get("order_id"),
            order_update_id=data.get("order_update_id", 0),
            done_commands=data.get("done_commands", 0),
            acknowledged=data.get("acknowledged", False),
            error=data.get("error"),
            created_at=data.get("created_at", ""),
            updated_at=data.get("updated_at", ""),
            dispatched_at=data.get("dispatched_at"),
            priority=int(data.get("priority", 0)), not_before=data.get("not_before"),
            deadline=data.get("deadline"), deadline_missed=bool(data.get("deadline_missed", False)),
            robot_group=data.get("robot_group"), system=data.get("system"),
            retry_of=data.get("retry_of"), external_id=data.get("external_id"), external_hash=data.get("external_hash"),
            depends_on=list(data.get("depends_on", [])),
            reroutes=int(data.get("reroutes", 0)), resume_from=int(data.get("resume_from", 0)),
            planned_robot=data.get("planned_robot"), planned_at=data.get("planned_at"),
            planned_cost=data.get("planned_cost"), reassign_count=int(data.get("reassign_count", 0)),
            target_groups=dict(data.get("target_groups") or {}),
        )


# =============================================================================
# JobStore — 영속화 + 메모리 인덱스
# =============================================================================

class JobStore:
    def __init__(self, data_root: Path | str) -> None:
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()     # jobs.json 쓰기끼리만 직렬화 (저장소 락과 별개)
        self._frozen: dict[str, str] = {}       # 끝난 작업의 직렬화 조각 (save 가 지운다)
        self._persist_delay = float(os.environ.get("FMS_JOBS_PERSIST_DELAY", "0") or 0)
        self._dirty: set[str] = set()
        self._batch_depth = 0                   # batch() 블록 깊이
        self._batched: set[str] = set()         # batch() 동안 미룬 사이트
        self._flush_timer: threading.Timer | None = None
        if self._persist_delay > 0:
            atexit.register(self.flush)
        self._sites_root = Path(data_root) / "sites"
        self._jobs: dict[str, Job] = {}
        self._seq: dict[str, int] = {}   # site_id -> 마지막으로 쓴 번호
        # 작업 생성 시 명령을 보정하는 후크 (site_id, 명령, 해석된 단계) -> (명령, 해석된 단계). 도킹 진입 노드 삽입이 쓴다.
        self.command_expander = None
        self.target_groups = None       # fms_server.target_groups.TargetGroups (main 이 넣는다)
        self._load_all()

    # -- 영속화 ----------------------------------------------------------

    def _jobs_path(self, site_id: str) -> Path:
        _check_seg(site_id, "site_id")
        return self._sites_root / site_id / JOBS_FILE

    def _load_all(self) -> None:
        if not self._sites_root.is_dir():
            return
        for site_dir in sorted(p for p in self._sites_root.iterdir() if p.is_dir()):
            path = site_dir / JOBS_FILE
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                log.error("jobs.json 로드 실패 %s: %s", site_dir.name, exc)
                continue
            self._seq[site_dir.name] = int(data.get("seq", 0))
            for job_id, entry in (data.get("jobs") or {}).items():
                try:
                    self._jobs[job_id] = Job.from_dict(job_id, entry)
                except (KeyError, ValueError, JobError) as exc:
                    log.error("job %r 엔트리 무시: %s", job_id, exc)
        if self._jobs:
            log.info("job %d개 로드", len(self._jobs))

    @contextlib.contextmanager
    def batch(self):
        """이 블록 안의 저장(durable 제외)은 모아 두었다가 블록이 끝날 때 사이트마다 한 번 쓴다.

        대기 작업 500건이 한 배정 주기에 처음 대기 사유를 받으면 저장마다 jobs.json 을 통째로 다시 써서 주기가
        3~5 초가 됐다 (QA RS-44). 블록은 겹쳐 쓸 수 있고 바깥 블록이 끝날 때 쓴다."""
        with self._lock:
            self._batch_depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._batch_depth -= 1
                sites = set()
                if self._batch_depth == 0:
                    sites, self._batched = self._batched, set()
            for site_id in sorted(sites):
                self._persist_site(site_id)

    def _persist_site(self, site_id: str) -> None:
        """jobs.json 을 쓴다. FMS_JOBS_PERSIST_DELAY(초)가 있으면 그동안 바뀐 것을 모아 한 번에 쓴다.

        작업 기록이 쌓이면 jobs.json 이 수 MB 가 되는데, 작업 상태가 바뀔 때마다(교통 대기 사유 포함) 통째로 다시 쓰면
        FMS 가 CPU 를 다 써서 로봇 상태 처리가 수십 초 밀린다 (cleanroom2 10대 시험, 3.6 MB 에서 45 초 지연)."""
        if self._batch_depth > 0:
            self._batched.add(site_id)
            return
        if self._persist_delay <= 0:
            self._write_site(site_id)
            return
        self._dirty.add(site_id)
        if self._flush_timer is None:
            self._flush_timer = threading.Timer(self._persist_delay, self.flush)
            self._flush_timer.daemon = True
            self._flush_timer.start()

    def flush(self) -> None:
        """모아 둔 jobs.json 쓰기를 지금 한다 (종료할 때도 부른다)."""
        with self._lock:
            if self._flush_timer is not None:
                self._flush_timer.cancel()
                self._flush_timer = None
            sites, self._dirty = self._dirty, set()
        for site_id in sorted(sites):
            self._write_site(site_id)

    def _write_site(self, site_id: str) -> None:
        """jobs.json 을 쓴다. 락 안에서는 바뀐 작업만 직렬화하고(끝난 작업은 조각을 캐시해 둔다), 파일 쓰기는 락 밖에서 한다.

        예전에는 락을 쥔 채 작업 수천 건을 들여쓰기 JSON 으로 통째로 만들어 0.5 초마다 수백 ms 씩 저장소 락을 막았다
        (배정 루프가 JobStore.get 에서 시간의 15% 를 기다렸다). 조각은 압축 JSON 이다 (읽는 쪽은 json.load)."""
        path = self._jobs_path(site_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            parts = []
            for job in self._jobs.values():
                if job.site_id != site_id:
                    continue
                fragment = self._frozen.get(job.job_id)
                if fragment is None:
                    fragment = json.dumps(job.to_dict(), ensure_ascii=False, separators=(",", ":"))
                    if job.status.terminal:
                        self._frozen[job.job_id] = fragment
                parts.append(f"{json.dumps(job.job_id, ensure_ascii=False)}:{fragment}")
            seq = self._seq.get(site_id, 0)
        text = f'{{"seq":{seq},"jobs":{{{",".join(parts)}}}}}\n'
        with self._write_lock:
            temporary = path.with_suffix(".tmp")
            temporary.write_text(text, encoding="utf-8")
            temporary.replace(path)

    def save(self, job: Job, durable: bool = False) -> None:
        """작업을 저장한다. durable=True 면 FMS_JOBS_PERSIST_DELAY 가 있어도 jobs.json 을 지금 쓴다.

        오더를 발행하기 직전(배정)에는 durable 로 쓴다: 지연 쓰기 창 안에서 FMS 가 죽으면 재시작 후 그 작업이
        PENDING 으로 돌아가 다른 로봇에 또 배정되고, 오더를 받은 로봇도 계속 실행해 같은 작업을 두 로봇이 한다 (QA D-01)."""
        now = durable and self._persist_delay > 0
        with self._lock:
            self._jobs[job.job_id] = job
            self._frozen.pop(job.job_id, None)
            if not now:
                self._persist_site(job.site_id)
        if now:
            self._write_site(job.site_id)   # 파일 쓰기는 저장소 락 밖에서

    # -- CRUD ----------------------------------------------------------

    def create(
        self, site_id: str, commands: list[dict], robot_id: Optional[str] = None,
        *, auto_assign=False, preset_name=None, resolved_steps=None,
        priority: int = 0, not_before=None, deadline=None, robot_group=None, system=None,
        retry_of=None, external_id=None, depends_on=None, target_groups=None,
    ) -> Job:
        _check_seg(site_id, "site_id")
        if not commands:
            raise JobError("job 에 명령이 하나도 없다")
        parsed = [_parse_command(e) for e in commands]
        count = len(parsed)
        if self.command_expander is not None:
            parsed, resolved_steps = self.command_expander(site_id, parsed, resolved_steps)
        if target_groups and len(parsed) != count:
            raise JobError("목적지 묶음(group:)은 도킹 명령과 함께 쓸 수 없다")
        # 묶음은 호출자가 미리 풀어 줄 수 있다 (게시판 API 는 좌표 스냅샷을 만들기 전에 expand_group_commands 로 푼다)
        groups = dict(target_groups) if target_groups else self._expand_groups(site_id, parsed)
        if robot_id is not None:
            _check_seg(robot_id, "robot_id")
        not_before, deadline = parse_time(not_before, "not_before"), parse_time(deadline, "deadline")
        with self._lock:
            depends_on = self._check_dependencies(site_id, depends_on or [])
            n = self._seq.get(site_id, 0) + 1
            self._seq[site_id] = n
            job_id = f"{site_id}-J{n:04d}"
            waiting = any(self._jobs[d].status != JobStatus.SUCCESS for d in depends_on)
            job = Job(job_id=job_id, site_id=site_id, commands=parsed, robot_id=robot_id,
                      status=JobStatus.BLOCKED if waiting else JobStatus.PENDING,
                      auto_assign=auto_assign, preset_name=preset_name,
                      resolved_steps=copy.deepcopy(resolved_steps or []),
                      priority=int(priority), not_before=not_before, deadline=deadline,
                      robot_group=robot_group or None, system=system, retry_of=retry_of,
                      external_id=external_id, depends_on=depends_on, target_groups=groups)
            if retry_of is not None and retry_of in self._jobs:
                self._move_dependency(retry_of, job_id)
            self._jobs[job_id] = job
            self._persist_site(site_id)
        log.info("job 생성: %s (명령 %d개, 로봇 %s)", job_id, len(parsed), robot_id or "-")
        return job

    def expand_group_commands(self, site_id: str, commands: list[dict]) -> tuple[list[dict], dict]:
        """명령 dict 목록에서 묶음 target 을 첫 location 으로 바꾼 사본과 {명령 번호: 묶음 이름}."""
        from fms_server.target_groups import TargetGroupError, group_name
        out, groups = [], {}
        for i, entry in enumerate(commands):
            name = group_name(entry.get("target"))
            if name is not None:
                if self.target_groups is None:
                    raise JobError("목적지 묶음(group:)을 쓸 수 없다 (서버 설정 없음)")
                try:
                    entry = {**entry, "target": self.target_groups.members(site_id, name)[0]}
                except TargetGroupError as exc:
                    raise JobError(str(exc)) from None
                groups[str(i)] = name
            out.append(entry)
        return out, groups

    def _expand_groups(self, site_id: str, parsed: list) -> dict:
        """target 'group:<이름>' 명령을 묶음의 첫 location 으로 바꿔 두고 {명령 번호: 묶음 이름} 을 돌려준다.
        실제 칸은 배정 때 JobCoordinator._bind_targets 가 고른다 (fms_server/target_groups.py)."""
        from fms_server.target_groups import TargetGroupError, group_name
        out = {}
        for i, command in enumerate(parsed):
            name = group_name(getattr(command, "target", None))
            if name is None:
                continue
            if self.target_groups is None:
                raise JobError("목적지 묶음(group:)을 쓸 수 없다 (서버 설정 없음)")
            try:
                command.target = self.target_groups.members(site_id, name)[0]
            except TargetGroupError as exc:
                raise JobError(str(exc)) from None
            out[str(i)] = name
        return out

    def dependents(self, job_id: str) -> list[Job]:
        """job_id 를 선행으로 가진 작업들."""
        with self._lock:
            return [j for j in self._jobs.values() if job_id in j.depends_on]

    def _check_dependencies(self, site_id: str, depends_on) -> list[str]:
        """선행 목록 검증 (락 안). 새 작업만 기존 작업을 가리키므로 순환·자기 참조는 생기지 않는다."""
        if isinstance(depends_on, str) or not all(isinstance(d, str) for d in depends_on):
            raise JobError("depends_on 은 job_id 문자열 목록이어야 한다")
        result = list(dict.fromkeys(depends_on))   # 순서 유지 중복 제거
        for dep in result:
            pre = self._jobs.get(dep)
            if pre is None or pre.site_id != site_id:
                raise JobDependencyError(f"선행 작업 {dep} 이 site {site_id} 에 없다")
            if pre.status in (JobStatus.FAILED, JobStatus.CANCELED):
                raise JobDependencyError(f"선행 작업 {dep} 은 이미 {pre.status.value} — 재시도한 작업을 선행으로 지정해라")
        return result

    def _move_dependency(self, old: str, new: str) -> None:
        """재시도: old 를 기다리던 작업이 새 작업 new 를 기다리게 한다 (락 안, 영속화는 호출자가 한 번에)."""
        if self._jobs[old].status == JobStatus.SUCCESS:
            return   # 이미 풀려 기다리는 작업이 없다
        for job in self._jobs.values():
            if old in job.depends_on and job.status == JobStatus.BLOCKED:
                job.depends_on = [new if d == old else d for d in job.depends_on]
                job.touch()
                log.info("선행 이전: %s 는 이제 %s 대신 %s 를 기다린다", job.job_id, old, new)

    def create_system(self, site_id: str, robot_id: str, plan: list[dict], system: str, label: str) -> Job:
        """목적지 명령 없이 stage 계획만 가진 시스템 작업 (승강기 칸 내 복구)."""
        _check_seg(site_id, "site_id")
        _check_seg(robot_id, "robot_id")
        with self._lock:
            n = self._seq.get(site_id, 0) + 1
            self._seq[site_id] = n
            job = Job(job_id=f"{site_id}-J{n:04d}", site_id=site_id, commands=[], robot_id=robot_id,
                      plan=copy.deepcopy(plan), system=system, preset_name=label)
            self._jobs[job.job_id] = job
            self._persist_site(site_id)
        return job

    def by_external_id(self, site_id: str, external_id: str) -> Optional[Job]:
        with self._lock:
            return next((j for j in self._jobs.values()
                         if j.site_id == site_id and j.external_id == external_id), None)

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise JobNotFound(f"job {job_id!r} 없음")
        return job

    def list(self, site_id: Optional[str] = None) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        if site_id is not None:
            jobs = [j for j in jobs if j.site_id == site_id]
        return sorted(jobs, key=lambda j: j.job_id)

    def in_progress(self, site_id: str) -> list[Job]:
        """수행 중(배정·작업·취소 중)인 작업. 정렬하지 않는다 (list 는 작업 수천 건을 정렬한다)."""
        busy = (JobStatus.ASSIGNED, JobStatus.WORKING, JobStatus.CANCELING)
        with self._lock:
            return [j for j in self._jobs.values() if j.site_id == site_id and j.status in busy]

    def jobs_for_robot(self, robot_id: str, *, status: Optional[JobStatus] = None) -> list[Job]:
        with self._lock:
            jobs = [j for j in self._jobs.values() if j.robot_id == robot_id]
        if status is not None:
            jobs = [j for j in jobs if j.status == status]
        return jobs

    def delete(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise JobNotFound(f"job {job_id!r} 없음")
            if job.status in (JobStatus.ASSIGNED, JobStatus.WORKING, JobStatus.CANCELING):
                raise JobError(f"job {job_id} 는 수행 중이다 — 먼저 취소해라")
            waiting = [j.job_id for j in self._jobs.values() if job_id in j.depends_on and not j.status.terminal]
            if waiting:
                raise JobError(f"job {job_id} 를 선행으로 기다리는 작업이 있다: {', '.join(waiting)}")
            del self._jobs[job_id]
            self._frozen.pop(job_id, None)
            self._persist_site(job.site_id)
        log.info("job 삭제: %s", job_id)


# =============================================================================
# Order 컴파일
# =============================================================================

def compile_to_order(job: Job, registry: SiteRegistry) -> Order:
    """
    작업 묶음의 이동/대기/도킹/주차 단계를 `Order`로 만든다. 모든 목적지는 같은 맵이어야 하고,
    그 맵은 배정 로봇의 배정 맵과 일치해야 한다. 여기서는 원본 노드를 만들고,
    dispatch에서 traffic.prepare가 대기·출구와 연속 통행 허가를 적용한다.
    """
    if job.robot_id is None:
        raise JobError("배정된 로봇이 없다")
    if not job.commands:
        raise JobError("명령이 없다")

    resolved = job.resolved_steps or resolve_steps(job.commands, job.site_id, registry)
    target_map = resolved[0]["map_id"]

    assignment = registry.assignment_for(job.robot_id)
    if assignment is None:
        raise JobError(f"로봇 {job.robot_id} 가 어느 site 에도 등록돼 있지 않다")
    if assignment.site_id != job.site_id:
        raise JobError(f"로봇 {job.robot_id} 는 다른 site({assignment.site_id})에 등록돼 있다")
    if assignment.map_id != target_map:
        raise JobError(
            f"로봇 {job.robot_id} 배정 맵은 {assignment.map_id!r} 인데 "
            f"job 목적지는 {target_map!r} 맵이다"
        )

    order_id = job.order_id or job.job_id
    nodes = []
    for i, (command, step) in enumerate(zip(job.commands, resolved, strict=True)):
        if i < job.resume_from:
            continue   # 재경로: 이미 끝낸 명령은 새 오더에 넣지 않는다
        action = None
        if isinstance(command, ActionCommand):
            kind = {"wait": ActionType.WAIT, "docking": ActionType.DOCK, "parking": ActionType.PARK,
                    "pickup": ActionType.PICK, "drop": ActionType.DROP}[command.kind]
            action = Action(action_id=f"{order_id}-a{i}", action_type=kind,
                            payload_id=command.params.get("payload_id"),
                            duration=command.duration, params=command.params)
            if command.kind == "docking":
                from fms_server.mapkit.chargers import require_charger
                require_charger(registry.map_store(job.site_id), target_map,
                                Pose(**step["pose"]), command.params["entry"])
        nodes.append(OrderNode(node_id=f"{order_id}-n{i}", sequence_id=len(nodes),
                               released=True, position=Pose(**step["pose"]), action=action))

    # FR-S-09 교착 해소: 회피 노드에 먼저 들러 잠시 머문 뒤 남은 명령을 잇는다 (원래 명령 번호에는 세지 않는다).
    detour = ((job.traffic or {}).get("rerouting") or {}).get("detour")
    if detour:
        wait = Action(action_id=f"{order_id}-detour-wait", action_type=ActionType.WAIT,
                      duration=float(detour.get("wait", DETOUR_WAIT_S)))
        nodes.insert(0, OrderNode(node_id=f"{order_id}-detour", sequence_id=0, released=True, action=wait,
                                  position=Pose(x=detour["x"], y=detour["y"], theta=detour.get("theta", 0.0))))
        for k, n in enumerate(nodes):
            n.sequence_id = k

    return Order(
        header_id=0,
        timestamp=time.time(),
        robot_id=job.robot_id,
        order_id=order_id,
        order_update_id=job.order_update_id or 1,
        task_id=job.job_id,
        nodes=nodes,
    )


# =============================================================================
# JobCoordinator — 디스패치 + 로봇 보고로 상태 되짚기
# =============================================================================

def _serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


class _FleetEventQueue:
    """fleet 이벤트를 받아 전용 스레드("fleet-events")에서 handler 로 넘긴다.

    State 는 로봇별로 마지막 것만 남긴다 (락이 밀린 동안 쌓인 옛 State 를 하나씩 처리할 필요가 없다 — State 는 누적 상태다).
    connection·factsheet·removed 는 하나도 버리지 않고 받은 순서대로 넘긴다. 같은 로봇의 connection 뒤에 온 State 는
    그 connection 보다 먼저 처리되지 않는다."""

    def __init__(self, handler) -> None:
        self._handler = handler
        self._cv = threading.Condition()
        self._items: deque = deque()        # [event] 상자 (State 상자는 새 State 로 내용을 바꾼다)
        self._latest: dict[str, list] = {}  # robot_id -> 아직 처리 안 된 State 상자
        self._busy = False
        self._stopped = False
        self.coalesced = 0                  # 합쳐서 건너뛴 옛 State 수 (관측용)
        self._thread = threading.Thread(target=self._run, name="fleet-events", daemon=True)
        self._thread.start()

    def put(self, event) -> None:
        with self._cv:
            if event.kind == "state":
                box = self._latest.get(event.robot_id)
                if box is not None:
                    box[0] = event
                    self.coalesced += 1
                    return
                box = [event]
                self._latest[event.robot_id] = box
            else:
                self._latest.pop(event.robot_id, None)   # 뒤에 오는 State 는 이 이벤트 다음 상자로
                box = [event]
            self._items.append(box)
            self._cv.notify()

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._items and not self._stopped:
                    self._cv.wait()
                if self._stopped and not self._items:
                    return
                box = self._items.popleft()
                event = box[0]
                if event.kind == "state" and self._latest.get(event.robot_id) is box:
                    del self._latest[event.robot_id]
                self._busy = True
            try:
                self._handler(event)
            except Exception:
                log.exception("fleet 이벤트 처리 실패 %s %s", event.kind, event.robot_id)
            finally:
                with self._cv:
                    self._busy = False
                    self._cv.notify_all()

    def drain(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        with self._cv:
            while self._items or self._busy:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
        return True

    def stop(self) -> None:
        with self._cv:
            self._stopped = True
            self._cv.notify_all()
        self._thread.join(timeout=5)


class JobCoordinator:
    """
    job 을 로봇에 내려보내고(`dispatch`), 로봇 state 를 보고 job 상태를 옮긴다.
    fleet 리스너는 paho 스레드에서 불린다 — 여기서 하는 건 메모리 갱신 + 파일
    쓰기뿐이라 블로킹은 없다.
    """

    def __init__(
        self,
        fleet: Fleet,
        registry: SiteRegistry,
        store: JobStore,
        mqtt: FmsMqttClient,
        *,
        elevators=None,          # ElevatorStore 또는 그걸 돌려주는 callable (다층 job 용)
        elevator_ctl=None,       # ElevatorController (다층 job 용)
        door_ctl=None,           # DoorController (자동문 존 통과용)
        site_coordinator=None,   # SiteCoordinator: 층을 옮긴 로봇에 바로 SET_MAP 을 보낸다 (없으면 다음 state 때)
        events=None,             # EventLog (없으면 기록하지 않는다)
        app_db=None,             # lifespan이 소유한 공유 업무 DB (로드맵 저장/경로 조회)
        ai=None,                 # AIAdapter. 없거나 실패하면 기존 규칙 비용만 쓴다
    ) -> None:
        self._fleet = fleet
        self._registry = registry
        # 경로 실패 게시물 -> (다시 시도할 시각, 그때의 맵 버전). 경로 계산은 락 안에서 수백 ms 걸려
        # 매초 되풀이하면 MQTT State 처리(실시간 맵)가 몇 초씩 멈춘다.
        self._route_backoff = {}
        self._store = store
        self._mqtt = mqtt
        self._elevators_src = elevators
        self._ctl = elevator_ctl
        self._door_ctl = door_ctl
        self._site_coordinator = site_coordinator
        self._events = events
        self._app_db = app_db
        self.ai = ai
        self._ai_battery_history = {}
        self._battery_runtime_history = {}
        self._ai_decisions = {}
        self._order_forecast = {}       # 작업 ID -> 마지막으로 이벤트에 남긴 예상 대기 (초)
        self.battery = None      # BatteryManager: 충전 정책(min_job_charge)·비켜주기. 없으면 이전 동작
        self.assignment_policy = None  # PolicyTuner. 없으면 기존 상수 가중치
        self.allocation_strategy = None  # fn(site_id) -> {allocator, weights, default_max_inbound} (FR-S-04, StrategyConfig.allocation)
        # 배정 근거 기록 (FR-S-25): fn(job, robot_id, ranked, terms). main 이 assignment_log 저장을 건다.
        self.assignment_recorders: list = []
        # 현장별 선행 실패 정책 fn(site_id) -> HOLD|CASCADE_CANCEL (운영 규칙 FR-A-23). 없으면 DEPENDENCY_FAILURE_POLICY.
        self.dependency_policy = None
        # 장애 재배정 (FR-S-10, 12/5 팀장 결정: 조건부 자동 재배정). 메모리에만 둔다 (재시작하면 비워진다).
        self._replan_at: dict[str, float] = {}     # site_id -> 마지막 재계획 시각 (FR-S-21)
        self._opt_requests: dict = {}                  # 현장 → 락 밖에서 풀 OPT 입력 (FR-S-23)
        self._opt_warned: set[str] = set()          # ortools 없음 경고를 한 번만 남긴 현장 (FR-S-23)
        self._quarantine: dict[str, dict] = {}    # robot_id -> {order_id, job_id, last_cancel}: 옛 오더 취소 확인 전 배정 제외
        self._pending_drop: dict[str, dict] = {}  # robot_id -> {job_id, container, target}: 적재 후 장애, 복귀하면 DROP_ONLY
        self._lost_pending: dict[str, dict] = {}  # robot_id -> {at(단조), connection}: 끊김 확정 유예 중 (LOST_CONFIRM_S)
        # 재고 추적·미션 상태 (FR-S-19). 코디네이터 락 안(paho 스레드)에서 부르므로 짧게 끝내야 한다.
        self.command_listeners: list = []   # fn(job, index, command): pickup·drop 명령이 끝났다
        self.finish_listeners: list = []    # fn(job): 작업이 success·failed·canceled 가 됐다
        self._unsubscribe = None
        self._lock = threading.RLock()
        from fms_server.traffic import TrafficController
        self._traffic = TrafficController(registry, fleet, store, events=events, doors=door_ctl,
                                          app_db=app_db, ai=ai)
        self.traffic_policy = None   # 현장 교통 정책 기본값 (#37). main 이 StrategyConfig.traffic_defaults 를 넣는다

    @property
    def events(self):
        return self._events

    def _event(self, kind: str, job: Optional["Job"] = None, severity: str = "info", **data) -> None:
        """이벤트 로그에 남긴다 (큐에 넣기만 한다). 로그가 없으면 아무것도 안 한다."""
        if self._events is None:
            return
        if job is not None:
            data.setdefault("site_id", job.site_id)
            data.setdefault("robot_id", job.robot_id)
            data.setdefault("job_id", job.job_id)
            if job.preset_name:
                data.setdefault("preset", job.preset_name)
            if job.system:
                data.setdefault("system", job.system)       # KPI 는 시스템 작업을 따로 센다
        self._events.record(kind, severity=severity, **data)

    def _assign_snapshot(self, job: Job, state: State) -> dict:
        """배정 순간 FMS 가 알던 값 (AI 학습 특징 원본·누출 검사용). 교통 상태 + 최근 3분 게시 수·등록 대수."""
        now = time.time()
        snap = self.traffic.assign_snapshot(job, state, now)
        site_jobs = self._store.list(job.site_id)
        snap["jobs_posted_3m"] = sum(1 for j in site_jobs if (_epoch(j.created_at) or 0) >= now - 180)
        snap["pending"] = sum(1 for j in site_jobs if j.status == JobStatus.PENDING and j.job_id != job.job_id)
        try:
            snap["robots"] = len(self._registry.get_site(job.site_id).robots)
        except Exception:
            snap["robots"] = None
        order_density = snap["jobs_posted_3m"] / max(1, snap["robots"] or 0)
        for zone in snap.get("zones", []):
            zone["order_density"] = round(order_density, 3)
        nodes = (job.order_snapshot or {}).get("nodes", [])
        points = [(state.pose.x, state.pose.y)] + [
            (float(node["position"]["x"]), float(node["position"]["y"]))
            for node in nodes if isinstance(node, dict) and isinstance(node.get("position"), dict)
        ]
        distances = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])]
        snap["path_distances"] = [round(value, 3) for value in distances]
        snap["plan_dist_m"] = round(sum(distances), 3)
        snap["n_actions"] = sum(isinstance(command, ActionCommand) for command in job.commands)
        snap["action_s"] = round(sum(command.duration for command in job.commands
                                     if isinstance(command, ActionCommand)), 3)
        snap["zones_on_path"] = len(snap.get("zones", []))
        snap["floors"] = max(1, len({step["map_id"] for step in job.resolved_steps}))
        snap["commands"] = [command.to_dict() for command in job.commands]
        snap["soc_now"] = round(float(state.battery.charge), 3)
        snap["exp_wait_s"] = round(sum(
            (float(zone.get("queue_len", 0)) + float(zone.get("reserved_ahead", 0)))
            * float(zone.get("avg_pass_s", 0)) for zone in snap.get("zones", [])
        ), 3)
        decision = self._ai_decisions.get((job.job_id, job.robot_id))
        if decision:
            snap["exp_wait_s"] = decision["exp_wait_s"]
            snap["predicted_soc_after"] = decision["predicted_soc_after"]
            snap["ai"] = decision
        return snap

    def _drain_rate_5m(self, record, now: float) -> float:
        """후보 평가 시점까지 최근 5분 배터리 감소율(%/분)."""
        history = self._ai_battery_history.setdefault(record.robot_id, [])
        history.append((now, float(record.state.battery.charge)))
        history[:] = [sample for sample in history if sample[0] >= now - 300]
        if len(history) < 2 or history[-1][0] <= history[0][0]:
            return 0.0
        return max(0.0, (history[0][1] - history[-1][1]) / ((history[-1][0] - history[0][0]) / 60.0))

    def battery_remaining(self, site_id: str) -> dict:
        """등록 로봇별 작업 수락 기준까지 남은 주행시간을 추정한다.

        최근 5분의 비충전 State가 충분하면 실제 방전률을 사용한다. 실제 이력이
        부족할 때만 배정 시 저장한 AI 작업 후 SOC로 분당 소모율을 유도한다.
        둘 다 없으면 임의의 기본값을 만들지 않고 ``remaining_drive_s=None``을 반환한다.
        """
        now = time.time()
        policy = self._policy(site_id) or {}
        reserve = float(policy.get("min_job_charge", 20.0))
        site = self._registry.get_site(site_id)
        active_by_robot = {
            job.robot_id: job for job in self._store.list(site_id)
            if job.robot_id and not job.status.terminal and job.system != "charge"
        }
        rows = []
        assigned = set(site.robots)
        for record in sorted(self._fleet.all(), key=lambda item: item.robot_id):
            if record.robot_id not in assigned or record.state is None:
                continue
            state = record.state
            charge = float(state.battery.charge)
            history = self._battery_runtime_history.setdefault(record.robot_id, [])
            history.append((now, charge, bool(state.battery.charging)))
            history[:] = [sample for sample in history if sample[0] >= now - 300]
            usable = [sample for sample in history if not sample[2]]
            rate = 0.0
            source = "insufficient_data"
            model = None
            if len(usable) >= 2 and usable[-1][0] - usable[0][0] >= 10:
                elapsed_min = (usable[-1][0] - usable[0][0]) / 60.0
                rate = max(0.0, (usable[0][1] - usable[-1][1]) / elapsed_min)
                if rate > 0:
                    source = "observed"
            job = active_by_robot.get(record.robot_id)
            projection = (job.ai_projection.get("battery", {}) if job else {})
            if rate <= 0 and projection:
                duration_s = float(projection.get("estimated_job_s", 0) or 0)
                drop = float(projection.get("soc_now", charge)) - float(
                    projection.get("predicted_soc_after", charge))
                if duration_s > 0 and drop > 0:
                    rate = drop / (duration_s / 60.0)
                    source = str(projection.get("source", "rule"))
                    model = projection.get("model")
            charging = bool(state.battery.charging)
            remaining = None
            if not charging and rate > 0:
                remaining = max(0.0, charge - reserve) / rate * 60.0
            rows.append({
                "robot_id": record.robot_id,
                "soc": round(charge, 3), "reserve_soc": round(reserve, 3),
                "charging": charging,
                "drain_rate_pct_per_min": round(rate, 4) if rate > 0 else None,
                "remaining_drive_s": round(remaining, 1) if remaining is not None else None,
                "remaining_drive_min": round(remaining / 60.0, 1) if remaining is not None else None,
                "source": source, "model": model,
                "job_id": job.job_id if job else None,
                "status": "charging" if charging else "ready" if remaining is not None else "estimating",
            })
        return {"site_id": site_id, "generated_at": round(now, 3),
                "robots": rows, "count": len(rows)}

    # -- 통합 비용 (FR-S-22, 설계서 FN-22 · 그림 6.12 7~8단계) ------------------------------
    # 1차 비용 상위 k개(정책 topk, 기본 5) 후보만 예약 테이블에서 시험 계산(dry_reserve)해 대기 포함 도착 시각 순으로
    # 다시 줄 세운다. 시험 계산은 현장마다 주기당 dry_run_budget_ms(기본 300ms)까지만 하고, 그 뒤 후보는 1차 비용
    # 순서 그대로 뒤에 둔다. 예약 테이블이 있는 RESERVATION 맵의 단일 맵 작업만 대상이다 (ZONE 은 1차 비용 그대로).

    def _integrated_rank(self, job, order: list, records, site, alloc: dict, terms: dict, budgets: dict) -> list:
        try:
            resolved = job.resolved_steps or resolve_steps(job.commands, job.site_id, self._registry)
        except Exception:
            return order
        maps = {step["map_id"] for step in resolved}
        if len(maps) != 1:
            return order
        map_id = next(iter(maps))
        if self.traffic.options(job.site_id, map_id)["traffic_control"] != "RESERVATION":
            return order
        deadline = budgets.setdefault(job.site_id,
                                      time.monotonic() + float(alloc.get("dry_run_budget_ms") or 300) / 1000.0)
        by_id = {r.robot_id: r for r in records}
        scored = []
        for rid in order[:int(alloc.get("topk") or 5)]:
            if time.monotonic() > deadline:
                break   # 시간 상한: 남은 후보는 1차 비용 순서
            record, assignment = by_id.get(rid), site.robots.get(rid)
            if record is None or assignment is None or assignment.map_id != map_id:
                continue
            estimate = self._dry_arrival(job, record, assignment, resolved)
            if estimate is None:
                continue
            terms.setdefault(rid, {}).update(dry_wait_s=estimate["wait_s"], arrival_s=estimate["arrival_s"])
            scored.append((estimate["arrival_s"], order.index(rid), rid))
        if not scored:
            return order
        tested = [rid for _, _, rid in sorted(scored)]
        return tested + [rid for rid in order if rid not in tested]

    def _dry_arrival(self, job, record, assignment, resolved) -> Optional[dict]:
        """후보 로봇으로 오더를 시험 준비해 {wait_s, travel_s, arrival_s}. 예약 테이블은 바꾸지 않는다."""
        try:
            probe = copy.deepcopy(job)
            probe.robot_id = record.robot_id
            probe.resolved_steps = resolved
            probe.order_id = f"{job.job_id}-ai-probe"
            probe.order_update_id = 1
            probe.traffic = {}
            order = compile_to_order(probe, self._registry)
            self.traffic.prepare(probe, order, assignment.map_id, record.state, dry=True)
            return probe.traffic.get("dry_reservation")
        except Exception:
            log.debug("통합 비용 시험 계산 실패 %s/%s", job.job_id, record.robot_id, exc_info=True)
            return None

    def _bind_targets(self, job: Job, state, *, record_event: bool = False) -> None:
        """목적지 묶음 명령의 칸을 고른다 (fms_server/target_groups.py). 바로 앞 단계 위치에서 각 칸까지:
        - distance: 진행 중 작업 수가 적은 칸 -> 경로가 짧은 칸
        - rule/ai: 주행 시간(경로 길이 / 0.6 m/s) + 지나는 존(문·칸 점유 존)의 예상 대기 가 가장 작은 칸
        동시 접근 상한이 찬 칸은 빼고, 다 찼으면 지금 칸을 둔다 (배정 루프의 상한 검사가 기다리게 한다)."""
        groups = self._store.target_groups
        if not job.target_groups or groups is None or state is None:
            return
        from common.map_annotations import LocationType
        from fms_server.route_cost import V_AVG_MPS
        locations = self._registry.location_store(job.site_id)
        limit = int(self._allocation(job.site_id)[1].get("default_max_inbound") or 0)
        inbound_counts = self._inbound_counts(job.site_id, job.job_id)
        changed = False
        for index, name in sorted(job.target_groups.items(), key=lambda item: int(item[0])):
            i = int(index)
            if i < job.done_commands or i >= len(job.commands):
                continue
            try:
                members = groups.members(job.site_id, name)
            except Exception:
                continue
            steps = job.resolved_steps or resolve_steps(job.commands, job.site_id, self._registry)
            start = steps[i - 1]["pose"] if i > 0 else state.pose.model_dump()
            scored = []
            for member in members:
                try:
                    loc = locations.get(member)
                except LocationNotFound:
                    continue
                work = (LocationType.STATION.value, LocationType.STORAGE.value, LocationType.BUFFER.value)
                cap = loc.max_inbound or (limit if loc.type in work else 0)
                inbound = inbound_counts.get(member, 0)
                if cap > 0 and inbound >= cap:
                    continue
                try:
                    length, wait, _ = self.traffic.leg_forecast(job, loc.map_id, start,
                                                                {"x": loc.x, "y": loc.y, "theta": loc.theta}, state)
                except Exception:
                    log.debug("묶음 칸 비용 계산 실패 %s %s", job.job_id, member, exc_info=True)
                    continue
                policy = self.traffic.options(job.site_id, loc.map_id)["route_policy"]
                cost = (inbound, length) if policy == "distance" else (length / V_AVG_MPS + wait, inbound)
                scored.append((cost, member, round(length, 1), round(wait, 1), inbound))
            if not scored:
                continue
            scored.sort()
            best = scored[0][1]
            if job.commands[i].target != best:
                job.commands[i].target = best
                changed = True
            if record_event:
                self._event("job.target_chosen", job, "info", group=name, command=i, chosen=best,
                            candidates=[{"target": m, "length_m": L, "wait_s": w, "inbound": n}
                                        for _, m, L, w, n in scored[:5]])
        if changed:
            job.resolved_steps = resolve_steps(job.commands, job.site_id, self._registry)

    def _order_by_wait(self, pending: list, now: float) -> list:
        """오더 분산 (FR-S-15): 경로 정책이 rule/ai 인 맵의 작업은 지나는 존의 예상 대기만큼 늦게 게시된 것으로 보고
        줄을 다시 세운다 (우선순위는 그대로 먼저). 혼잡한 문으로 가는 작업을 잠시 미루고 한가한 쪽 작업을 먼저 준다.
        미루는 시간은 ORDER_DEFER_MAX_S 까지 (오래 기다린 작업이 계속 밀리지 않게). 예측 실패는 0 초로 본다."""
        state = next((record.state for record in self._fleet.available_robots() if record.state is not None), None)
        if state is None:
            return pending
        for job in pending:
            if job.target_groups:       # 묶음 칸은 지금 상황으로 미리 골라 둔다 (상한 검사·예상 대기가 그 칸 기준이 되게)
                try:
                    self._bind_targets(job, state)
                except Exception:
                    log.debug("묶음 칸 선택 실패 %s", job.job_id, exc_info=True)
        if len(pending) < 2:
            return pending
        delays = {}
        if len(self._order_forecast) > 5000:
            self._order_forecast.clear()
        for job in pending:
            if job.system or job.robot_id:
                continue
            try:
                steps = job.resolved_steps or resolve_steps(job.commands, job.site_id, self._registry)
                wait, forecast = self.traffic.job_wait_forecast(job, steps, state)
            except Exception:
                log.debug("작업 예상 대기 계산 실패 %s", job.job_id, exc_info=True)
                continue
            if wait <= 0:
                continue
            delays[job.job_id] = min(wait, ORDER_DEFER_MAX_S)
            previous = self._order_forecast.get(job.job_id)
            if previous is None or abs(previous - wait) >= 10:
                self._order_forecast[job.job_id] = wait
                self._event("job.wait_forecast", job, "info", expected_wait_s=round(wait, 1),
                            source=("ai" if any(f["source"] == "ai" for f in forecast) else "rule"),
                            zones=[{"zone_id": f["zone_id"], "expected_wait_s": f["expected_wait_s"]}
                                   for f in forecast if f["expected_wait_s"] > 0])
        if not delays:
            return pending
        return sorted(pending, key=lambda j: (-j.priority, (_epoch(j.created_at) or now) + delays.get(j.job_id, 0.0),
                                              j.job_id))

    def _ai_candidate_cost(self, job, policy, record, assignment, metrics) -> tuple[float, Optional[str]]:
        """AI 대기 비용과 작업 후 SOC를 후보 순위에 더한다. 안전 허가는 건드리지 않는다."""
        if self.ai is None:
            return 0.0, None
        now = time.time()
        snapshot = {"zones": []}
        route_options = self.traffic.options(assignment.site_id, assignment.map_id)
        # 후보마다 교통 오더를 시험 준비하는 것은 비싸다 (큰 맵의 여러 구간 작업이면 후보 하나에 1초 가까이, 작업 10건 ×
        # 후보 10대면 배정 루프 한 번이 1분을 넘어 코디네이터 락을 잡는다: cleanroom2 10대 시험). 그 결과(존 특징)를
        # 쓰는 곳은 assign_wait(후보 순위에 대기 비용)와 배터리 모델뿐이라, 둘 다 아니면 건너뛴다.
        # 경로 정책(route_policy rule/ai)은 배정된 로봇의 실제 준비(prepare)에서 문·존 선택에 쓰이므로 여기서 계산할 필요가 없다
        # (넣으면 후보마다 경로를 계산해 코디네이터 락을 오래 잡고, 그동안 State 처리가 밀려 로봇이 STALE 로 보였다).
        needs_traffic = (route_options["assign_wait"]
                         or not callable(getattr(self.ai, "has_model", None)) or self.ai.has_model("battery"))
        try:
            resolved = job.resolved_steps or resolve_steps(job.commands, job.site_id, self._registry)
            if needs_traffic and {step["map_id"] for step in resolved} == {assignment.map_id}:
                probe = copy.deepcopy(job)
                probe.robot_id = record.robot_id
                probe.resolved_steps = resolved
                probe.order_id = f"{job.job_id}-ai-probe"
                probe.order_update_id = 1
                order = compile_to_order(probe, self._registry)
                # dry: RESERVATION 맵이면 시험 오더를 예약 테이블에 넣지 않는다 (예전에는 probe 예약이 남았다)
                order = self.traffic.prepare(probe, order, assignment.map_id, record.state, dry=True)
                probe.order_snapshot = order.model_dump(mode="json")
                snapshot = self._assign_snapshot(probe, record.state)
        except Exception:
            log.debug("AI 후보 교통 특징 생성 실패 %s/%s", job.job_id, record.robot_id, exc_info=True)

        from fms_server.route_cost import RouteCostPolicy
        route_cost = RouteCostPolicy(route_options["route_policy"], ai=self.ai)
        waits = []
        for zone in snapshot.get("zones", []):
            features = {
                "map_id": assignment.map_id,
                "entries_1m": zone.get("entries_1m", 0),
                "entries_3m": zone.get("entries_3m", 0),
                "queue_len": zone.get("queue_len", 0),
                "queue_len_dir": zone.get("queue_len_dir", 0),
                "reserved_ahead": zone.get("reserved_ahead", 0),
                "avg_pass_s": zone.get("avg_pass_s", 0),
                "occupied": int(bool(zone.get("occupied"))),
                "occ_elapsed_s": zone.get("occ_elapsed_s", 0),
                "eta_to_wait_s": zone.get("eta_to_wait_s", 0),
                "order_density": zone.get("order_density", 0),
                "moving_robots": zone.get("moving_robots", 0),
                "floor_cap": zone.get("floor_cap", 1),
                "zone_id": zone.get("zone_id", "unknown"),
                "direction": zone.get("dir", "unknown"),
            }
            waits.append(route_cost.expected_wait(features))
        exp_wait = sum(prediction.seconds for prediction in waits)
        n_actions = sum(isinstance(command, ActionCommand) for command in job.commands)
        action_s = sum(command.duration for command in job.commands if isinstance(command, ActionCommand))
        battery = self.ai.predict_soc_after({
            "soc_now": record.state.battery.charge,
            "plan_dist_m": metrics["plan_dist_m"],
            "drain_rate_5m": self._drain_rate_5m(record, now),
            "n_actions": n_actions,
            "action_s": action_s,
            "zones_on_path": len(snapshot.get("zones", [])),
            "exp_wait_s": exp_wait,
            "floors": metrics["floors"],
        })
        decision = {
            "exp_wait_s": round(exp_wait, 3),
            "predicted_soc_after": round(battery.value, 3),
            "wait_source": ("distance" if not waits else
                            "ai" if any(item.source == "ai" for item in waits) else waits[0].source),
            "battery_source": battery.source,
            "battery_model": battery.model,
        }
        self._ai_decisions[(job.job_id, record.robot_id)] = decision
        if (policy and policy.get("enabled") and job.system != "charge"
                and battery.value < policy.get("min_job_charge", 0)):
            request_charge = getattr(self.battery, "request_predicted_charge", None)
            if callable(request_charge):
                request_charge(
                    job.site_id, record.robot_id, job.job_id, battery.value, source=battery.source)
            return 0.0, (f"예상 작업 후 배터리 {battery.value:.0f}% — 작업 수락 기준 "
                         f"{policy['min_job_charge']}% 미만")
        adjustment = route_cost.v_avg * exp_wait if route_options["assign_wait"] else 0.0
        return adjustment, None

    @staticmethod
    def _since(iso: Optional[str]) -> Optional[float]:
        start = _epoch(iso) if iso else None
        return round(time.time() - start, 2) if start else None

    @property
    def traffic(self):
        # 테스트·내장 실행에서 저장소를 교체해도 다른 데이터 루트의 예약을 섞지 않는다.
        if (self._traffic.registry is not self._registry or self._traffic.fleet is not self._fleet
                or self._traffic.jobs is not self._store):
            from fms_server.traffic import TrafficController
            self._traffic = TrafficController(self._registry, self._fleet, self._store, events=self._events,
                                              doors=self._door_ctl, app_db=self._app_db, ai=self.ai)
        self._traffic.site_policy = self.traffic_policy
        return self._traffic

    @property
    def lock(self):
        """작업 상태 변경은 모두 이 락 안에서 한다."""
        return self._lock

    # -- 수명 주기 ----------------------------------------------------

    def start(self) -> None:
        if FLEET_EVENT_THREAD:
            self._fleet_events = _FleetEventQueue(self._on_fleet_event)
            self._unsubscribe = self._fleet.add_listener(self._fleet_events.put)
        else:
            self._unsubscribe = self._fleet.add_listener(self._on_fleet_event)
        self._reconcile_elevator_leases()
        log.info("job 코디네이터 시작")

    def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        queue = getattr(self, "_fleet_events", None)
        if queue is not None:
            queue.stop()
            self._fleet_events = None

    def drain_fleet_events(self, timeout: float = 5.0) -> bool:
        """전용 스레드가 받은 로봇 보고를 다 처리할 때까지 기다린다 (시험·도구용)."""
        queue = getattr(self, "_fleet_events", None)
        return True if queue is None else queue.drain(timeout)

    def _ctl_do(self, name: str, *args, default=None):
        """승강기 제어기의 선택 기능 호출 (테스트용 가짜 제어기에는 없을 수 있다)."""
        method = getattr(self._ctl, name, None) if self._ctl is not None else None
        return method(*args) if method is not None else default

    def _reconcile_elevator_leases(self) -> None:
        """재시작 때 복원한 임대 중 주인 작업이 없거나 이미 끝난 것은 놓는다 ("확인 필요"는 유지)."""
        with self._lock:
            for eid, owner in (self._ctl_do("all_leases", default={}) or {}).items():
                if self._ctl_do("attention", eid):
                    continue
                try:
                    alive = not self._store.get(owner).status.terminal
                except JobNotFound:
                    alive = False
                if not alive:
                    log.warning("승강기 %s 임대 주인 %s 이(가) 없다 — 임대 해제", eid, owner)
                    self._ctl.release_lease(eid, owner)

    def in_car(self, job: Job) -> Optional[str]:
        """다층 작업의 로봇이 승강기 칸 안(탑승 오더를 보낸 뒤 ~ 임대 반납 전)이면 그 승강기 id."""
        if not job.plan or self._ctl is None or job.stage >= len(job.plan):
            return None
        for index, stage in enumerate(job.plan):
            if stage["t"] != "call" or self._ctl.lease_owner(stage["elevator_id"]) != job.job_id:
                continue
            eid = stage["elevator_id"]
            release = next((i for i in range(index + 1, len(job.plan))
                            if job.plan[i]["t"] == "release" and job.plan[i]["elevator_id"] == eid), len(job.plan))
            if job.stage <= index or job.stage > release:
                continue
            if job.stage == index + 1 and "sent_at" not in job.stage_data:
                continue   # 탑승 오더를 아직 안 보냈다 — 승강장 밖
            return eid
        return None

    # -- 디스패치 (API 핸들러) --------------------------------------

    @_serialized
    def dispatch(self, job_id: str, robot_id: Optional[str] = None) -> Job:
        if not getattr(self._mqtt, "connected", True):
            raise JobError("MQTT 연결을 기다리는 중입니다")
        job = self._store.get(job_id)
        if job.status != JobStatus.PENDING:
            raise JobError(f"job {job_id} 는 {job.status.value} 상태다 — pending 만 디스패치 가능")

        target_robot = robot_id or job.robot_id
        if not target_robot:
            raise JobError("배정할 로봇이 없다 (robot_id 를 줘라)")
        if target_robot in self._quarantine:
            raise JobError(f"{target_robot} 는 장애 뒤 옛 오더 취소 확인을 기다리는 중이다")

        if any(j.status in (JobStatus.ASSIGNED, JobStatus.WORKING, JobStatus.CANCELING)
               for j in self._store.jobs_for_robot(target_robot)):   # list() 는 전체를 정렬한다 (배정 시도마다 불린다)
            raise JobError(f"로봇 {target_robot}는 이미 다른 작업에 배정되어 있다")

        record = self._fleet.get(target_robot)
        if record is None or record.state is None:
            raise JobError(f"로봇 {target_robot} 의 state 를 아직 못 받았다")
        if record.state.battery.charge <= 0:
            raise JobError("배터리가 소진된 로봇에는 작업을 배정할 수 없다")
        policy = self._policy(job.site_id)
        if (policy and policy["enabled"] and job.system != "charge"
                and record.state.battery.charge < policy["min_job_charge"]):
            raise JobError(f"배터리 {record.state.battery.charge:.0f}% — 작업 수락 기준 "
                           f"{policy['min_job_charge']}% 미만 (충전 대기)")
        if not record.available_for_job(self._fleet.stale_after):
            raise JobError(
                f"로봇 {target_robot} 가 작업 수락 불가 상태다 ({record.state.display_state})"
            )

        assignment = self._registry.assignment_for(target_robot)
        if assignment is None or assignment.site_id != job.site_id:
            raise JobError(f"로봇 {target_robot} 가 site {job.site_id} 에 등록돼 있지 않다")
        # 점검 중인 로봇은 새 작업을 받지 않는다.
        if not assignment.in_service:
            raise JobError(f"로봇 {target_robot} 는 점검 중이다 (서비스 제외)")

        # 맵 버전 게이팅 — 오래된 금지구역 들고 도는 로봇에 job 안 준다
        try:
            map_store = self._registry.map_store(assignment.site_id)
            active_version = map_store.active_version(assignment.map_id)
        except Exception:
            active_version = None
        if not active_version:
            raise JobError(f"배정 맵 {assignment.map_id} 에 활성 버전이 없다")
        if record.state.map_id != map_store.map_uid(assignment.map_id):
            raise JobError("로봇이 보고한 맵 ID가 배정 맵과 다르다")
        if record.state.map_version != active_version:
            raise JobError(
                f"로봇 {target_robot} 맵 버전({record.state.map_version})이 "
                f"배정 맵 활성 버전({active_version})과 다르다 — SET_MAP 동기화 대기"
            )

        if job.target_groups:
            self._bind_targets(job, record.state, record_event=True)   # 묶음 칸은 배정하는 순간 다시 고른다
        resolved = job.resolved_steps or resolve_steps(job.commands, job.site_id, self._registry)
        if {r["map_id"] for r in resolved} != {assignment.map_id}:
            if self.traffic.options(job.site_id,assignment.map_id)['traffic_control'] == 'RESERVATION':
                raise JobError('현재 예약 전략은 단일 맵 작업을 지원합니다. 다층 작업은 ZONE을 사용하세요.')
            return self._dispatch_multi(job, target_robot, assignment.map_id, resolved)

        previous_robot = job.robot_id
        job.robot_id = target_robot
        # 막힌 통로로 오더를 다시 만들 때는 order_id 를 바꾼다 (같은 id 를 다시 보내면 로봇이 끝난 오더로 무시한다).
        job.order_id = f"{job.job_id}-r{job.reroutes}" if job.reroutes else job.job_id
        job.order_update_id = 1
        job.acknowledged = False
        job.done_commands = job.resume_from
        job.error = None

        try:
            order = compile_to_order(job, self._registry)
            from fms_server.traffic import TrafficError
            try:
                order = self.traffic.prepare(job, order, assignment.map_id, record.state)
            except TrafficError as exc:
                raise RouteBlocked(str(exc), getattr(exc, "robot_specific", True)) from None
        except JobError:
            job.robot_id = previous_robot
            raise
        job.order_snapshot = order.model_dump(mode="json")
        snapshot = self._assign_snapshot(job, record.state)   # 이 작업이 예약을 잡기 전 상태
        if snapshot.get("ai"):
            decision = snapshot["ai"]
            job.ai_projection["battery"] = {
                "soc_now": snapshot["soc_now"],
                "predicted_soc_after": decision["predicted_soc_after"],
                "estimated_job_s": round(
                    snapshot["plan_dist_m"] / 0.6 + snapshot["action_s"] + snapshot["exp_wait_s"], 3),
                "source": decision["battery_source"],
                "model": decision.get("battery_model"),
            }
        update = self.traffic.update(job)
        if update is not None:
            order = update
            job.order_update_id = order.order_update_id
            job.order_snapshot = order.model_dump(mode="json")
        job.status = JobStatus.ASSIGNED
        job.dispatched_at = _now_iso()
        job.touch()
        self._store.save(job, durable=True)   # 발행 전에 배정을 디스크에 남긴다 (QA D-01)
        try:
            self._mqtt.publish_order(order)
        except Exception as exc:
            # 전송 성공 여부가 불명확하면 재배정하지 않고 예약 상태를 유지한다.
            job.error = f"오더 전송 확인 필요: {exc}"
            self._store.save(job)
        log.info("job 디스패치: %s -> %s (노드 %d개)", job_id, target_robot, len(order.nodes))
        self._event("job.assigned", job, nodes=len(order.nodes), waited=self._since(job.created_at),
                    reroutes=job.reroutes, snapshot=snapshot)
        self._ai_decisions.pop((job.job_id, target_robot), None)
        return job

    # -- 다층 job ----------------------------------------------------

    def _elevators(self):
        src = self._elevators_src
        return src() if callable(src) else src

    def _dispatch_multi(self, job: Job, robot_id: str, start_map: str, resolved: list[dict]) -> Job:
        from fms_server.route import RouteError, build_plan
        elevators = self._elevators()
        if elevators is None or self._ctl is None:
            raise JobError("다층 이동에는 승강기 설정과 제어기가 필요하다")
        try:
            rec = self._fleet.get(robot_id)
            pose = rec.state.pose if rec and rec.state else None
            busy = frozenset(e for e in (st.get("elevator_id") for j in self._store.list() if j.plan and not j.status.terminal
                                         and j.job_id != job.job_id for st in j.plan) if e)
            plan = build_plan(job.commands, resolved, start_map, job.site_id, elevators, registry=self._registry,
                              start_xy=(pose.x, pose.y) if pose else None, avoid=busy,
                              unavailable=self._ctl_do("unavailable", default=frozenset()))
        except RouteError as exc:
            raise JobError(str(exc)) from None
        job.robot_id = robot_id
        job.resolved_steps = resolved
        job.plan, job.stage, job.stage_data = plan, 0, {}
        job.order_id = job.job_id
        job.order_update_id = 1
        job.acknowledged = False
        job.done_commands = 0
        job.error = None
        job.status = JobStatus.ASSIGNED
        job.dispatched_at = _now_iso()
        job.touch()
        self._store.save(job)
        log.info("다층 job 디스패치: %s -> %s (stage %d개)", job.job_id, robot_id, len(plan))
        self._event("job.assigned", job, stages=len(plan), waited=self._since(job.created_at),
                    snapshot=self._assign_snapshot(job, rec.state) if rec and rec.state else None)
        self._step_multi(job)
        return job

    @_serialized
    def tick_multifloor(self) -> None:
        """진행 중인 다층 job 을 한 걸음씩. 로봇/승강기 이벤트가 없어도 시간 초과를 보게 주기적으로 부른다."""
        for job in self._store.list():
            if job.plan and job.status in (JobStatus.ASSIGNED, JobStatus.WORKING):
                try:
                    self._step_multi(job)
                except Exception:
                    log.exception("다층 job %s 진행 중 오류", job.job_id)
                    self._fail_multi(job, "내부 오류 (서버 로그 확인)")

    def on_elevator_state(self, _car) -> None:
        self.tick_multifloor()

    def _fail_multi(self, job: Job, message: str) -> None:
        self._finish(job, JobStatus.FAILED, message)

    def _release_elevators(self, job: Job) -> None:
        """job 이 잡고 있는 승강기를 놓는다 (실패/취소 때)."""
        if self._ctl is None:
            return
        inside = self.in_car(job) if job.status != JobStatus.SUCCESS else None
        self._ctl_do("forget", job.job_id)
        for st in job.plan:
            eid = st.get("elevator_id")
            if eid and self._ctl.lease_owner(eid) == job.job_id:
                if eid == inside and hasattr(self._ctl, "mark_attention"):
                    # 로봇이 칸 안에 남았을 수 있다. 임대와 문 열림(hold)을 유지하고 운영자 확인을 기다린다.
                    if not self._ctl.attention(eid):
                        self._ctl.mark_attention(eid, job.job_id, job.robot_id,
                                                 f"작업 {job.job_id} {'취소' if job.status == JobStatus.CANCELED else '실패'} — 로봇이 칸 안")
                    continue
                self._ctl.release(eid)
                self._ctl.release_lease(eid, job.job_id)

    def _advance_stage(self, job: Job) -> bool:
        if job.stage < len(job.plan) and job.plan[job.stage]['t'] == 'order':
            # 끝난 오더의 허가를 호출/탑승/맵 전환 단계에서 다시 획득하지 않는다.
            self.traffic.end_wait(job, "stage")
            job.traffic = {}
        job.stage += 1
        job.stage_data = {}
        if job.stage >= len(job.plan):
            before, job.done_commands = job.done_commands, len(job.commands)
            self._commands_done(job, before)   # 진행률에 안 잡힌 마지막 명령까지 (FR-S-19)
            self._finish(job, JobStatus.SUCCESS, None)
            return False
        job.touch()
        self._store.save(job)
        return True

    def _step_multi(self, job: Job) -> None:
        for _ in range(12):  # 한 번에 여러 stage 가 끝날 수 있다 (release 등은 바로 끝난다)
            if job.status not in (JobStatus.ASSIGNED, JobStatus.WORKING) or job.stage >= len(job.plan):
                return
            record = self._fleet.get(job.robot_id)
            if record is None or record.state is None:
                return
            fatal = [e for e in record.state.errors if e.level == ErrorLevel.FATAL]
            if fatal:
                self._fault(job, "; ".join(e.error_type for e in fatal))
                return
            if not self._run_stage(job, job.plan[job.stage], record):
                return

    def _run_stage(self, job: Job, stage: dict, record) -> bool:
        """stage 하나를 진행. 끝나서 다음으로 넘어갔으면 True."""
        now = time.time()
        sd = job.stage_data
        state = record.state
        kind = stage["t"]
        sd.setdefault("t0", now)

        if kind == "order":
            oid = f"{job.job_id}-s{job.stage}"
            if "sent_at" not in sd:
                store = self._registry.map_store(job.site_id)
                if not state.is_available or state.map_id != store.map_uid(stage["map_id"]):
                    return False
                order = self._stage_order(job, stage, oid)
                from fms_server.traffic import TrafficError
                try:
                    order = self.traffic.prepare(job, order, stage["map_id"], state)
                except TrafficError as exc:
                    self._fail_multi(job, str(exc))
                    return False
                job.order_id, job.order_update_id = oid, 1
                job.order_snapshot = order.model_dump(mode="json")
                update = self.traffic.update(job)
                if update is not None:
                    order = update
                    job.order_update_id = order.order_update_id
                    job.order_snapshot = order.model_dump(mode="json")
                sd["sent_at"] = now
                job.touch()
                self._store.save(job, durable=True)
                try:
                    self._mqtt.publish_order(order)
                except Exception as exc:
                    self._fail_multi(job, f"오더 전송 실패: {exc}")
                return False
            if state.order_id == oid:
                if not sd.get("ack"):
                    sd["ack"] = True
                    if not job.acknowledged:
                        self._event("job.working", job)
                    job.status = JobStatus.WORKING
                    job.acknowledged = True
                self._stage_progress(job, state)
                return False
            if sd.get("ack"):
                if state.order_id is not None:
                    self._fail_multi(job, "로봇이 다른 오더로 전환됨")
                elif state.state == RobotState.ERROR:
                    self._fail_multi(job, "로봇이 ERROR 상태")
                elif state.state in (RobotState.IDLE, RobotState.CHARGING):
                    before = job.done_commands
                    for n in stage["nodes"]:
                        if n["cmd"] is not None:
                            job.done_commands = max(job.done_commands, n["cmd"] + 1)
                    self._commands_done(job, before)
                    return self._advance_stage(job)
                return False
            if now - sd["sent_at"] > ORDER_ACK_TIMEOUT:
                self._fail_multi(job, f"로봇이 오더를 받지 않았다 ({ORDER_ACK_TIMEOUT:.0f}초)")
            return False

        ctl = self._ctl
        if ctl is None:
            self._fail_multi(job, "엘리베이터 제어기가 없다")
            return False

        if kind == "call":
            eid, map_id = stage["elevator_id"], stage["map_id"]
            sd.setdefault("wait0", now)
            car_now = ctl.state(eid)
            broken = (car_now is not None and not getattr(car_now, "in_service", True)) or bool(self._ctl_do("attention", eid))
            if broken or now - sd["wait0"] > ELEVATOR_WAIT_TIMEOUT:
                why = "장애" if broken else f"호출 대기 {ELEVATOR_WAIT_TIMEOUT:.0f}초 초과"
                if self._reroute(job, eid, why):
                    return True
                sd["wait0"] = now     # 예비 승강기가 없다 — 계속 기다리고 알린다
                if broken:
                    msg = f"승강기 {eid} 장애 — 예비 승강기 없음, 복구 대기"
                    if job.error != msg:
                        job.error = msg
                        self._store.save(job)
                    sd["t0"] = now
                    return False
            ride = next((st for st in job.plan[job.stage+1:] if st["t"] == "ride"), None)
            if ride and not self.traffic.acquire_floor(job, ride["to_map"], future=True):
                job.error = "도착 층 동시 이동 대수 제한 — 탑승 전 대기"
                sd["t0"] = now
                self._store.save(job)
                return False
            if ctl.lease_owner(eid) != job.job_id and self._registry.get_site(job.site_id).evacuating:
                msg = "대피 중 — 승강기 신규 임대 금지"
                if job.error != msg:
                    job.error = msg
                    self._store.save(job)
                sd["t0"] = now
                return False
            if not ctl.acquire(eid, job.job_id):
                msg = f"승강기 {eid} 를 다른 작업({ctl.lease_owner(eid)})이 쓰는 중"
                if job.error != msg:
                    job.error = msg
                    self._store.save(job)
                sd["t0"] = now
                return False
            if job.error:
                job.error = None
            car = ctl.state(eid)
            if car is None:
                if now - sd["t0"] > 60:
                    self._fail_multi(job, f"승강기 {eid} 제어기 응답이 없다")
                return False
            if car.open_at(map_id) and car.held and sd.get("called"):
                return self._advance_stage(job)
            if not sd.get("called") or (now - sd["called_at"] > 8 and car.target != map_id and car.at != map_id):
                ctl.call(eid, map_id, hold=True)
                sd["called"], sd["called_at"] = True, now
                self._store.save(job)
            elif now - sd["t0"] > 180:
                self._fail_multi(job, f"승강기 {eid} 가 {map_id} 에 오지 않았다")
            return False

        if kind == "ride":
            eid, to_map = stage["elevator_id"], stage["to_map"]
            ctl.acquire(eid, job.job_id)
            car = ctl.state(eid)
            if not sd.get("go"):
                if car is None:
                    return False
                ctl.go(eid, to_map, hold=True)
                ctl.release(eid)  # 출발 층 문 붙잡기를 푼다 (GO 가 먼저 큐에 들어갔다)
                sd["go"], sd["go_at"] = True, now
                self._store.save(job)
                return False
            if car is not None and car.open_at(to_map) and car.held:
                return self._advance_stage(job)
            if now - sd["go_at"] > 300:
                self._fail_multi(job, f"승강기 {eid} 가 {to_map} 에 도착하지 않았다")
            return False

        if kind == "switch":
            # 하차를 마쳤다 (아직 출발 층 맵). 지금 자세를 기록해 두고 배정 맵을 바꾼다 -> SET_MAP
            store = self._registry.map_store(job.site_id)
            to_map = stage["to_map"]
            if not sd.get("switched"):
                nxt = job.plan[job.stage + 1] if job.stage + 1 < len(job.plan) else None
                if nxt is not None and nxt["t"] == "localize":
                    nxt["robot_pose"] = [state.pose.x, state.pose.y, state.pose.theta]
                self._registry.register_robot(job.site_id, job.robot_id, to_map)
                if self._site_coordinator is not None:
                    self._site_coordinator.notify_robot(job.robot_id)
                sd["switched"] = True
                self._store.save(job)
            if state.map_id == store.map_uid(to_map) and state.map_version == store.active_version(to_map):
                return self._advance_stage(job)
            if now - sd["t0"] > 180:
                self._fail_multi(job, f"로봇이 맵 {to_map} 를 받지 못했다")
            return False

        if kind == "localize":
            store = self._registry.map_store(job.site_id)
            uid, version = store.map_uid(stage["map_id"]), store.active_version(stage["map_id"])
            if state.map_id != uid or state.map_version != version:
                if now - sd["t0"] > 180:
                    self._fail_multi(job, f"로봇이 맵 {stage['map_id']} 를 받지 못했다")
                return False
            pose = {"x": stage["x"], "y": stage["y"], "theta": stage["theta"]}  # 시스템이 아는 자세 = 힌트
            if "tp_at" not in sd:
                # 시뮬: 출발 층 맵 위에서 하차한 몸을 도착 층 같은 자리로 옮긴다 (하차 오차는 그대로 옮긴다)
                from common.elevator_proto import topic_sim_teleport
                from fms_server.route import transfer_pose
                body = pose
                if stage.get("robot_pose") and stage.get("ref_from") and stage.get("ref_to"):
                    x, y, th = transfer_pose(stage["robot_pose"], stage["ref_from"], stage["ref_to"])
                    body = {"x": x, "y": y, "theta": th}
                ctl.publish_json(topic_sim_teleport(job.robot_id), body | {"map_id": uid})
                sd["tp_at"] = now
                self._store.save(job)
                return False
            if "hint_at" not in sd:
                if now - sd["tp_at"] < 0.6:
                    return False
                send_instant(self._mqtt, job.robot_id, InstantActionType.INIT_POSITION, pose | {"map_id": uid})
                sd["hint_at"] = now
                sd["tries"] = sd.get("tries", 0) + 1
                self._store.save(job)
                return False
            elapsed = now - sd["hint_at"]
            if record.last_state_at and record.last_state_at > sd["hint_at"] + 1.3:
                if state.localization == LocalizationState.LOCALIZED:
                    return self._advance_stage(job)
                if state.localization == LocalizationState.UNLOCALIZED or elapsed > 10:
                    if sd["tries"] >= 3:
                        self._fail_multi(job, "새 맵에서 로컬라이징 실패 (힌트 3회)")
                    else:
                        del sd["hint_at"]
            return False

        if kind == "release":
            eid = stage["elevator_id"]
            ctl.release(eid)
            ctl.release_lease(eid, job.job_id)
            return self._advance_stage(job)

        self._fail_multi(job, f"알 수 없는 stage {kind!r}")
        return False

    def _reroute(self, job: Job, eid: str, why: str) -> bool:
        """탑승 전(호출 단계)인 작업을 다른 승강기로 돌린다. 계획을 바꿨으면 True."""
        from fms_server.route import RouteError, build_plan
        elevators = self._elevators()
        stage = job.plan[job.stage]
        record = self._fleet.get(job.robot_id)
        if elevators is None or record is None or record.state is None:
            return False
        done = job.done_commands
        commands = job.commands[done:]
        resolved = job.resolved_steps[done:]
        if not commands:
            return False
        busy = frozenset(e for e in (st.get("elevator_id") for j in self._store.list() if j.plan and not j.status.terminal
                                     and j.job_id != job.job_id for st in j.plan) if e)
        unavailable = frozenset(self._ctl_do("unavailable", default=frozenset())) | {eid}
        try:
            plan = build_plan(commands, resolved, stage["map_id"], job.site_id, elevators, registry=self._registry,
                              start_xy=(record.state.pose.x, record.state.pose.y), avoid=busy, unavailable=unavailable)
        except RouteError:
            if not job.stage_data.get("no_backup"):
                job.stage_data["no_backup"] = True
                self._event("elevator.reroute", job, "warning", elevator_id=eid, reason=why, result="예비 승강기 없음")
            return False
        for st in plan:   # 잘라낸 명령 기준 번호를 원래 번호로 되돌린다
            for node in st.get("nodes", []):
                if node.get("cmd") is not None:
                    node["cmd"] += done
        if self._ctl.lease_owner(eid) == job.job_id:
            self._ctl.release(eid)
            self._ctl.release_lease(eid, job.job_id)
        self._ctl_do("forget", job.job_id)
        job.plan = job.plan[:job.stage] + plan
        job.stage_data = {}
        job.error = None
        job.touch()
        self._store.save(job)
        new = next((st["elevator_id"] for st in plan if st["t"] == "call"), None)
        self._event("elevator.reroute", job, "warning", elevator_id=eid, to=new, reason=why)
        log.info("job %s 승강기 %s -> %s 전환 (%s)", job.job_id, eid, new, why)
        return True

    # -- 승강기 칸 내 복구 (운영자) ------------------------------------

    @_serialized
    def recover_elevator(self, site_id: str, elevator_id: str, robot_id: Optional[str], action: str,
                         *, actor: Optional[str] = None) -> dict:
        """'확인 필요' 승강기를 푼다.

        - release: 칸이 비었음을 운영자가 확인했다. 문 열림을 풀고 임대를 놓는다.
        - exit: 지금 층 문이 열려 있을 때 로봇에 후진 하차 STRAIGHT 오더를 보낸다. 칸이 다른 층에 서 있으면
          하차 뒤 그 층 맵으로 바꾸고 위치를 다시 잡는다. 끝나면 임대를 놓는다.
        """
        from fms_server.route import ELEVATOR_STRAIGHT_SPEED, _node
        ctl = self._ctl
        if ctl is None or not hasattr(ctl, "attention"):
            raise JobError("엘리베이터 제어기가 없다")
        attention = ctl.attention(elevator_id)
        if attention is None:
            raise JobConflict(f"승강기 {elevator_id} 는 확인 필요 상태가 아니다")
        owner = ctl.lease_owner(elevator_id)
        robot_id = robot_id or attention.get("robot_id")
        if action == "release":
            ctl.release(elevator_id)
            if owner:
                ctl.release_lease(elevator_id, owner)
            ctl.clear_attention(elevator_id)
            self._event("elevator.recover", site_id=site_id, robot_id=robot_id, elevator_id=elevator_id,
                        action="release", actor=actor)
            return {"elevator_id": elevator_id, "action": "release", "job_id": None}
        if action != "exit":
            raise JobError("action 은 exit 또는 release")
        if not robot_id:
            raise JobError("하차시킬 로봇을 지정하세요")
        elevators = self._elevators()
        elevator = elevators.get(site_id, elevator_id)
        assignment = self._registry.assignment_for(robot_id)
        record = self._fleet.get(robot_id)
        if assignment is None or assignment.site_id != site_id or record is None or record.state is None:
            raise JobError(f"로봇 {robot_id} 의 상태를 알 수 없다")
        if not record.available_for_job(self._fleet.stale_after):
            raise JobConflict(f"로봇 {robot_id} 가 오더를 받을 수 없는 상태다 ({record.state.display_state})")
        if any(j.robot_id == robot_id and j.status in (JobStatus.ASSIGNED, JobStatus.WORKING, JobStatus.CANCELING)
               for j in self._store.list()):
            raise JobConflict(f"로봇 {robot_id} 의 이전 작업이 아직 끝나지 않았다")
        car = ctl.state(elevator_id)
        if car is None or car.at is None or car.door != "OPEN":
            raise JobConflict("승강기 문이 열려 있지 않다 — 문이 열린 층에서만 하차시킬 수 있다")
        stops = {s.map_id: s for s in elevator.stops}
        if assignment.map_id not in stops or car.at not in stops:
            raise JobError("로봇의 맵 또는 승강기가 선 층이 이 승강기의 정지 층이 아니다")
        here = elevators.geometry(site_id, stops[assignment.map_id])
        there = elevators.geometry(site_id, stops[car.at])
        pose = record.state.pose
        plan = [{"t": "order", "map_id": assignment.map_id, "label": f"승강기 {elevator_id} 하차 (후진, 복구)", "nodes": [
            _node((pose.x, pose.y, here.inside[2]), action={
                "type": "straight", "params": {"distance": -there.distance, "speed": ELEVATOR_STRAIGHT_SPEED}})]},
            {"t": "release", "elevator_id": elevator_id}]
        if car.at != assignment.map_id:
            plan += [{"t": "switch", "from_map": assignment.map_id, "to_map": car.at},
                     {"t": "localize", "map_id": car.at, "x": there.outside[0], "y": there.outside[1],
                      "theta": there.outside[2], "ref_from": list(here.outside), "ref_to": list(there.outside)}]
        job = self._store.create_system(site_id, robot_id, plan, "recover", "승강기 하차 복구")
        if owner and not ctl.transfer(elevator_id, owner, job.job_id):
            self._store.delete(job.job_id)
            raise JobConflict("승강기 임대를 넘겨받지 못했다")
        if not owner:
            ctl.clear_attention(elevator_id)
            ctl.acquire(elevator_id, job.job_id)
            ctl.mark_attention(elevator_id, job.job_id, robot_id, "하차 복구 중")
        job.order_id, job.order_update_id = job.job_id, 1
        job.status = JobStatus.ASSIGNED
        job.dispatched_at = _now_iso()
        job.touch()
        self._store.save(job)
        self._event("elevator.recover", job, elevator_id=elevator_id, action="exit", actor=actor, floor=car.at)
        self._step_multi(job)
        return {"elevator_id": elevator_id, "action": "exit", "job_id": job.job_id}

    def _stage_order(self, job: Job, stage: dict, oid: str) -> Order:
        kinds = {"wait": ActionType.WAIT, "docking": ActionType.DOCK, "parking": ActionType.PARK,
                 "pickup": ActionType.PICK, "drop": ActionType.DROP,
                 "straight": ActionType.STRAIGHT}
        nodes = []
        for i, n in enumerate(stage["nodes"]):
            action = None
            if n["action"]:
                a = n["action"]
                action = Action(action_id=f"{oid}-a{i}", action_type=kinds[a["type"]],
                                payload_id=a.get("params", {}).get("payload_id"),
                                duration=a.get("duration", 0.0), params=a.get("params", {}))
            nodes.append(OrderNode(node_id=f"{oid}-n{i}", sequence_id=i, released=True,
                                   position=Pose(x=n["x"], y=n["y"], theta=n["theta"]), action=action))
        return Order(header_id=0, timestamp=time.time(), robot_id=job.robot_id, order_id=oid,
                     order_update_id=1, task_id=job.job_id, nodes=nodes)

    def _stage_progress(self, job: Job, state: State) -> None:
        status = {a.action_id: a.status for a in state.action_states}
        stage = job.plan[job.stage]
        before = job.done_commands
        for node in (job.order_snapshot or {}).get("nodes", []):
            source = job.traffic.get("sources", {}).get(node["node_id"], node["sequence_id"])
            if job.traffic and node["node_id"] not in job.traffic["sources"]:
                continue
            src = stage["nodes"][source]
            if node.get("action"):
                if status.get(node["action"]["action_id"]) != ActionStatus.FINISHED:
                    break
            elif not (state.last_node_id == node["node_id"] or state.last_node_sequence_id > node["sequence_id"]):
                break
            if src["cmd"] is not None:
                job.done_commands = max(job.done_commands, src["cmd"] + 1)
        if job.done_commands != before:
            job.touch()
            self._store.save(job)
            self._commands_done(job, before)

    @_serialized
    def cancel(self, job_id: str, *, actor: Optional[str] = None, reason: Optional[str] = None) -> Job:
        job = self._store.get(job_id)
        if job.status.terminal or job.status == JobStatus.CANCELING:
            raise JobError(f"job {job_id} 는 이미 종료됐다 ({job.status.value})")

        dispatched = job.status in (JobStatus.ASSIGNED, JobStatus.WORKING)
        if dispatched and job.robot_id:
            send_instant(self._mqtt, job.robot_id, InstantActionType.CANCEL_ORDER)

        job.status = JobStatus.CANCELING if dispatched else JobStatus.CANCELED
        job.planned_robot = None
        job.touch()
        self._store.save(job)
        log.info("job 취소: %s", job_id)
        self._event("job.cancel_requested", job, actor=actor, reason=reason)
        if job.status == JobStatus.CANCELED:
            self._event("job.canceled", job, actor=actor)
            self._resolve_dependents(job)
            self._notify_finished(job)
        return job

    def _commands_done(self, job: Job, before: int) -> None:
        """명령 before..done_commands-1 이 끝났다. pickup·drop 이면 재고 리스너에 알린다 (FR-S-19).
        진행 경로가 여럿이라 같은 명령을 두 번 알릴 수 있다 — 리스너는 같은 보고를 다시 받아도 결과가 같아야 한다."""
        upto = min(job.done_commands, len(job.commands))
        for index in range(max(before, 0), upto):
            command = job.commands[index]
            if command.kind in ("pickup", "drop"):
                for listener in self.command_listeners:
                    try:
                        listener(job, index, command)
                    except Exception:   # 재고 기록 실패가 작업 진행을 막지 않게 한다
                        log.exception("명령 완료 리스너 실패: %s #%d", job.job_id, index)

    def _notify_finished(self, job: Job) -> None:
        for listener in self.finish_listeners:
            try:
                listener(job)
            except Exception:
                log.exception("작업 종료 리스너 실패: %s", job.job_id)

    def _resolve_dependents(self, job: Job) -> None:
        """job 이 끝났다 — 이 작업을 선행으로 기다리던 blocked 작업을 처리한다 (FR-S-20, 설계서 6.2-26).

        success 면 선행이 모두 success 인 작업을 pending 으로 푼다. failed·canceled 면 정책에 따라
        HOLD: blocked 로 두고 경고 이벤트(운영자가 선행을 재시도하면 참조가 옮겨진다), CASCADE_CANCEL: 후속도 취소한다.
        """
        for other in self._store.dependents(job.job_id):
            if other.status != JobStatus.BLOCKED:
                continue
            if job.status == JobStatus.SUCCESS:
                if all(self._dependency_done(d) for d in other.depends_on):
                    other.status = JobStatus.PENDING
                    other.touch()
                    self._store.save(other)
                    log.info("선행 완료: %s blocked -> pending", other.job_id)
                    self._event("job.unblocked", other, pre_job_id=job.job_id)
            elif dependency_policy(self.dependency_policy, job.site_id) == DEPENDENCY_CASCADE:
                self.cancel(other.job_id, actor="system", reason=f"선행 {job.job_id} {job.status.value}")
            else:
                self._event("job.dependency_failed", other, "warning", pre_job_id=job.job_id,
                            pre_status=job.status.value)

    def _dependency_done(self, job_id: str) -> bool:
        try:
            return self._store.get(job_id).status == JobStatus.SUCCESS
        except JobNotFound:
            return False

    def _policy(self, site_id: str) -> Optional[dict]:
        return self.battery.policy(site_id) if self.battery is not None else None

    def allocate_pending(self, now: Optional[float] = None):
        if _PROFILE_ALLOC:
            # 진단: 이 스레드만 10 ms 마다 스택을 찍어 느린 주기에서 시간이 어디 쓰였는지 남긴다 (cProfile 은 다른 스레드도 센다)
            import collections
            import sys
            import threading as _threading
            target = _threading.get_ident()
            samples: collections.Counter = collections.Counter()
            done = _threading.Event()

            def sample():
                while not done.wait(0.01):
                    frame = sys._current_frames().get(target)
                    names = []
                    while frame is not None:
                        code = frame.f_code
                        if "fms_server" in code.co_filename or "common" in code.co_filename:
                            names.append(f"{code.co_filename.rsplit('/', 1)[-1]}:{code.co_name}")
                        frame = frame.f_back
                    samples[" < ".join(names[:7])] += 1

            sampler = _threading.Thread(target=sample, daemon=True)
            started = time.monotonic()
            sampler.start()
            try:
                return self._allocate_pending(now)
            finally:
                done.set()
                sampler.join()
                if time.monotonic() - started > SLOW_TICK_S:
                    total = sum(samples.values()) or 1
                    log.warning("배정 주기 표본 %d개:\n%s", total, "\n".join(
                        f"  {n * 100 // total:3d}% {stack}" for stack, n in samples.most_common(12)))
        return self._allocate_pending(now)

    def _allocate_pending(self, now: Optional[float] = None):
        """게시판 배정 한 주기. 배정·사전 배정은 락 안에서, OPT 풀이(CP-SAT, 최대 opt_limit_sec)는 락 밖에서 한다.

        풀이 동안 API·State 처리가 락을 기다리지 않게 하려는 것이다. 풀이 결과는 다시 락을 잡고 그때 상태로 반영한다
        (`_apply_opt_plan` 이 작업 상태를, `dispatch` 가 로봇 가용성을 다시 확인한다).
        """
        with self._store.batch():   # 한 주기의 대기 사유 갱신을 jobs.json 한 번 쓰기로 묶는다 (QA D-17)
            self._allocate_locked(now)
        self._solve_opt_requests()

    @_serialized
    def _allocate_locked(self, now: Optional[float] = None):
        """게시판 배정. 작업은 우선순위(높은 것 먼저) → 게시 순, 로봇은 비용(거리·배터리) 순.

        전체 최적 할당은 하지 않는다 (우선순위 순 greedy). 충돌 검사는 dispatch에서 다시 한다.
        """
        if not getattr(self._mqtt, "connected", True):
            return
        t0 = time.monotonic()
        self.tick_traffic()
        t1 = time.monotonic()
        self.tick_multifloor()
        now = time.time() if now is None else now
        from fms_server.assign import cost_rank, rank_candidates
        dry_budget: dict = {}      # 현장 → 이번 주기 통합 비용 시험 계산 마감 (monotonic, FR-S-22)
        self._dispatch_planned()   # 사전 배정 로봇이 비었으면 그 작업부터 (FR-S-21)
        pending = sorted((j for j in self._store.list()
                          if j.status == JobStatus.PENDING and j.auto_assign),
                         key=lambda j: (-j.priority, j.created_at, j.job_id))
        t2 = time.monotonic()
        pending = self._order_by_wait(pending, now)
        t3 = time.monotonic()
        staging_cache: dict = {}   # 현장 → 대기 위치 복귀 시스템 작업 (작업 수천 건 정렬을 pending 마다 하지 않게)
        for job in pending:
            deadline = _epoch(job.deadline)
            if deadline is not None and now > deadline and not job.deadline_missed:
                # 마감을 넘겨도 실패 처리하지 않는다. 이벤트·알림만 남긴다.
                job.deadline_missed = True
                self._store.save(job)
                self._event("job.deadline_missed", job, "warning", deadline=job.deadline)
            start = _epoch(job.not_before)
            if start is not None and now < start:
                reason = "예약 시각 전"
                if job.error != reason:
                    job.error = reason
                    self._store.save(job)
                continue
            reason = "같은 현장·맵의 가용 로봇을 기다리는 중"
            try:
                site = self._registry.get_site(job.site_id)
            except Exception:
                continue
            versions = self._site_versions(job.site_id)
            backoff = self._route_backoff.get(job.job_id)
            if backoff is not None and now < backoff[0] and backoff[1] == versions:
                continue   # 지난번 경로 실패 이유(job.error)를 그대로 둔다
            self._route_backoff.pop(job.job_id, None)
            blocked = site.allocation_blocked
            if blocked:
                if job.error != blocked:
                    job.error = blocked
                    self._store.save(job)
                continue
            strategy, alloc = self._allocation(job.site_id)
            # 동시 접근 상한 (FR-S-24 · FR-S-04): 전략과 상관없이. location.max_inbound 가 있으면 그것, 스테이션은 현장 기본
            full = self._inbound_full(job, int(alloc.get("default_max_inbound") or 0))
            if full:
                if job.error != full:
                    job.error = full
                    self._store.save(job)
                continue
            records = []
            for record in self._fleet.available_robots():
                if job.robot_id and record.robot_id != job.robot_id:
                    continue
                if record.robot_id in self._quarantine:
                    reason = "장애 뒤 옛 오더 취소 확인 대기 로봇"
                    continue
                assignment = site.robots.get(record.robot_id)
                if assignment is None:
                    continue
                if site.paused_for(assignment.map_id):
                    reason = "현장 정지 중"
                    continue
                records.append(record)
            try:
                policy = self._policy(job.site_id)
                ai_cost = (lambda record, assignment, metrics:
                           self._ai_candidate_cost(job, policy, record, assignment, metrics))
                weights = self.assignment_policy.get(job.site_id) if self.assignment_policy is not None else None
                terms: dict = {}
                order, why = rank_candidates(job, records, self._registry, self._elevators(),
                                             policy, ai_cost if self.ai is not None else None, weights, terms)
                if strategy == "COST" and order:
                    ai_scale = float(alloc.get("congestion_lambda", 0.8)) if alloc.get("use_ai_congestion") else 0.0
                    order = cost_rank(job, records, terms, weights=alloc.get("weights") or {}, now=now,
                                      inbound=self._inbound(job.site_id, self._first_target(job), job.job_id),
                                      others=self._positions(), ai_scale=ai_scale)
                    if alloc.get("topk"):
                        order = order[:int(alloc["topk"])]   # 후보 수 k (FR-A-12)
                if strategy in ("COST", "OPT") and alloc.get("integrated_cost") and len(order) > 1:
                    order = self._integrated_rank(job, order, records, site, alloc, terms, dry_budget)
            except Exception:
                log.exception("후보 순위 계산 실패 %s — 로봇 ID 순으로 대체", job.job_id)
                order, why = sorted(r.robot_id for r in records), None
                terms = {}
            if why and not order:
                reason = why
            dispatched = False
            for robot_id in order:
                try:
                    self.dispatch(job.job_id, robot_id)
                    dispatched = True
                    for recorder in self.assignment_recorders:
                        try:
                            recorder(job, robot_id, order, terms, strategy=strategy)
                        except Exception:   # 기록 실패가 배정을 막지 않게 한다
                            log.exception("배정 근거 기록 실패: %s", job.job_id)
                    break
                except RouteBlocked as exc:
                    reason = str(exc)
                    self._route_backoff[job.job_id] = (now + ROUTE_RETRY_SECONDS, versions)
                    if not exc.robot_specific:
                        break   # 다른 로봇도 같은 구간에서 실패한다
                except JobError as exc:
                    reason = str(exc)
            if dispatched:
                self._route_backoff.pop(job.job_id, None)
            else:
                self._preempt_staging(job, site, staging_cache)
                if job.error != reason:
                    job.error = reason
                    self._store.save(job)
        t4 = time.monotonic()
        self._plan_ahead(now)
        t5 = time.monotonic()
        if t5 - t0 > SLOW_TICK_S:
            log.warning("배정 주기 느림 %.1fs (교통 %.1f, 사전 %.1f, 오더 정렬 %.1f, 배정 %.1f, 사전 배정 %.1f, pending %d)",
                        t5 - t0, t1 - t0, t2 - t1, t3 - t2, t4 - t3, t5 - t4, len(pending))

    # -- 사전 배정·재배치 (FR-S-21, 설계서 UC-S13 · 그림 6.32) ------------------------
    # COST·OPT 이고 정책 preassign 일 때만. 배정 루프 뒤 남은 PENDING 작업을 작업 중인 로봇에 PLANNED 로 미리 정한다
    # (로봇당 1건). 오더는 그 로봇이 비면 보낸다. opt_period_sec 마다(우선순위 5 작업이 새로 오면 바로) PLANNED 를 다시
    # 계산해 비용이 reassign_threshold_pct 이상 줄고 reassign_count < reassign_max 이면 바꾼다. 비는 로봇이 더 나으면
    # PENDING 으로 풀어 일반 배정에 맡긴다. 오더 발행 reassign_lock_sec 전부터는 바꾸지 않는다. 오더를 보내기 전이라
    # 로봇 쪽 취소가 필요 없다.

    def _active_job(self, robot_id: str) -> Optional[Job]:
        return next((j for j in self._store.jobs_for_robot(robot_id)
                     if j.status in (JobStatus.ASSIGNED, JobStatus.WORKING, JobStatus.CANCELING)), None)

    def _planned_jobs(self) -> list:
        return [j for j in self._store.list() if j.status == JobStatus.PLANNED]

    def _release_plan(self, job: Job, reason: str, *, count: bool = False) -> None:
        """PLANNED → PENDING (사전 배정 취소). count 면 재배치 횟수를 센다."""
        old = job.planned_robot
        job.status, job.planned_robot, job.planned_cost = JobStatus.PENDING, None, None
        if count:
            job.reassign_count += 1
        job.error = reason
        job.touch()
        self._store.save(job)
        self._event("job.plan_released", job, from_robot=old, reason=reason, reassign_count=job.reassign_count)

    def _dispatch_planned(self) -> None:
        for job in sorted(self._planned_jobs(), key=lambda j: (-j.priority, j.planned_at or "", j.job_id)):
            robot_id = job.planned_robot
            record = self._fleet.get(robot_id) if robot_id else None
            assignment = self._registry.assignment_for(robot_id) if robot_id else None
            alive = (record is not None and record.liveness(self._fleet.stale_after) == RobotLiveness.ONLINE
                     and assignment is not None and assignment.site_id == job.site_id and assignment.in_service
                     and robot_id not in self._quarantine)
            if not alive:
                self._release_plan(job, f"사전 배정 로봇 {robot_id} 사용 불가")
                continue
            if self._active_job(robot_id) is not None:
                continue   # 아직 앞 작업 중
            if not record.available_for_job(self._fleet.stale_after):
                continue   # 끝났지만 아직 IDLE 보고 전
            # 오더 직전에 일반 배정과 같은 조건을 다시 본다: 대피·현장/맵 정지, 동시 접근 상한(FR-S-24).
            # 걸리면 PLANNED 로 두고 기다린다 (사전 배정은 유지, 이유만 남긴다)
            wait = self._planned_wait_reason(job, assignment)
            if wait:
                if job.error != wait:
                    job.error = wait
                    self._store.save(job)
                continue
            job.status = JobStatus.PENDING
            try:
                self.dispatch(job.job_id, robot_id)
            except JobError as exc:
                job.status = JobStatus.PLANNED   # _release_plan 이 PENDING 으로 되돌린다
                self._release_plan(job, f"사전 배정 오더 실패: {exc}")
                continue
            job.planned_robot = None   # 배정 근거는 사전 배정 때 남겼다
            self._store.save(job)

    def _planned_wait_reason(self, job: Job, assignment) -> Optional[str]:
        """사전 배정 작업을 지금 보내면 안 되는 이유 (없으면 None)."""
        try:
            site = self._registry.get_site(job.site_id)
        except Exception:
            return "현장 조회 실패"
        if site.allocation_blocked:
            return site.allocation_blocked
        if site.paused_for(assignment.map_id):
            return "현장 정지 중"
        _, alloc = self._allocation(job.site_id)
        return self._inbound_full(job, int(alloc.get("default_max_inbound") or 0))

    def _plan_cost(self, job: Job, record, current: Job, alloc: dict, now: float) -> Optional[float]:
        """작업 중인 로봇이 지금 작업을 끝낸 뒤 이 작업을 맡는 비용 (COST 5항, 거리는 직선 근사)."""
        from fms_server.assign import cost_rank
        if not job.resolved_steps or not current.resolved_steps or record.state is None:
            return None
        end, goal = current.resolved_steps[-1], job.resolved_steps[0]
        if end["map_id"] != goal["map_id"]:
            return None   # 층을 넘는 사전 배정은 하지 않는다
        remaining = self._remaining_m(record, current)
        travel = remaining + math.hypot(end["pose"]["x"] - goal["pose"]["x"], end["pose"]["y"] - goal["pose"]["y"])
        terms = {record.robot_id: {"travel": travel, "floor": 0.0, "wait": 0.0}}
        cost_rank(job, [record], terms, weights=alloc.get("weights") or {}, now=now,
                  inbound=self._inbound(job.site_id, self._first_target(job), job.job_id), others=self._positions())
        return terms[record.robot_id]["total"]

    @staticmethod
    def _remaining_m(record, current: Job) -> float:
        """앞 작업의 남은 거리 근사: 로봇 위치 → 아직 안 끝난 목적지들을 차례로 (직선)."""
        steps = current.resolved_steps[min(current.done_commands, len(current.resolved_steps) - 1):] \
            if current.resolved_steps else []
        x, y = record.state.pose.x, record.state.pose.y
        total = 0.0
        for step in steps:
            total += math.hypot(step["pose"]["x"] - x, step["pose"]["y"] - y)
            x, y = step["pose"]["x"], step["pose"]["y"]
        return total

    def _idle_cost(self, job: Job, site, alloc: dict, now: float, exclude=()) -> tuple[Optional[str], Optional[float]]:
        """지금 비어 있는 로봇 중 가장 싼 로봇과 비용 (COST)."""
        from fms_server.assign import cost_rank, rank_candidates
        records = [r for r in self._fleet.available_robots()
                   if r.robot_id in site.robots and r.robot_id not in self._quarantine and r.robot_id not in exclude
                   and self._active_job(r.robot_id) is None
                   and not any(p.planned_robot == r.robot_id for p in self._planned_jobs())
                   and not site.paused_for(site.robots[r.robot_id].map_id)]
        if not records:
            return None, None
        terms: dict = {}
        order, _ = rank_candidates(job, records, self._registry, self._elevators(), self._policy(job.site_id),
                                   None, None, terms)
        if not order:
            return None, None
        order = cost_rank(job, records, terms, weights=alloc.get("weights") or {}, now=now,
                          inbound=self._inbound(job.site_id, self._first_target(job), job.job_id),
                          others=self._positions())
        return order[0], terms[order[0]]["total"]

    def _busy_candidates(self, job: Job, site, taken: set):
        """사전 배정 후보: 작업 중이고 PLANNED 가 없는 같은 현장 로봇 [(record, 지금 작업)]."""
        from fms_server.assign import eligible
        out = []
        for record in self._fleet.all():
            rid = record.robot_id
            if rid in taken or rid in self._quarantine or rid not in site.robots:
                continue
            if job.robot_id and rid != job.robot_id:
                continue
            current = self._active_job(rid)
            if current is None or current.system or current.status == JobStatus.CANCELING:
                continue
            if record.liveness(self._fleet.stale_after) != RobotLiveness.ONLINE or record.state is None:
                continue
            if eligible(job, record, self._registry.assignment_for(rid), self._policy(job.site_id)):
                continue
            out.append((record, current))
        return out

    def _plan_ahead(self, now: float) -> None:
        sites: dict = {}
        for job in self._store.list():
            if job.status in (JobStatus.PENDING, JobStatus.PLANNED):
                sites.setdefault(job.site_id, []).append(job)
        for site_id, jobs in sites.items():
            strategy, alloc = self._allocation(site_id)
            if strategy == "GREEDY" or not alloc.get("preassign", False):
                continue
            try:
                site = self._registry.get_site(site_id)
            except Exception:
                continue
            if site.allocation_blocked:
                continue
            if str(alloc.get("allocator") or "").upper() == "OPT" and self._opt_plan(site, jobs, alloc, now):
                continue   # OPT 가 처리했다 (해가 없으면 아래 COST 로 계산)
            self._replan(site, jobs, alloc, now)
            self._preassign(site, jobs, alloc, now)

    def _preassign(self, site, jobs: list, alloc: dict, now: float) -> None:
        from fms_server.assign import resolve_strategy
        taken = {j.planned_robot for j in self._planned_jobs()}
        pending = sorted((j for j in jobs if j.status == JobStatus.PENDING and j.auto_assign and not j.system),
                         key=lambda j: (-j.priority, j.created_at, j.job_id))
        for job in pending:
            start = _epoch(job.not_before)
            if (start is not None and now < start) or job.job_id in self._route_backoff:
                continue
            if self._inbound_full(job, int(alloc.get("default_max_inbound") or 0)):
                continue
            best = None
            for record, current in self._busy_candidates(job, site, taken):
                cost = self._plan_cost(job, record, current, alloc, now)
                if cost is not None and (best is None or (cost, record.robot_id) < best[:2]):
                    best = (cost, record.robot_id)
            if best is None:
                continue
            cost, robot_id = best
            job.status, job.planned_robot, job.planned_cost = JobStatus.PLANNED, robot_id, cost
            job.planned_at, job.error = _now_iso(), None
            job.touch()
            self._store.save(job)
            taken.add(robot_id)
            self._event("job.planned", job, planned_robot=robot_id, cost=round(cost, 3))
            for recorder in self.assignment_recorders:
                try:
                    recorder(job, robot_id, [robot_id], {robot_id: {"total": round(cost, 3), "planned": True}},
                             strategy=resolve_strategy(alloc.get("allocator")), trigger_kind="ASSIGN")
                except Exception:
                    log.exception("배정 근거 기록 실패: %s", job.job_id)

    def _replan(self, site, jobs: list, alloc: dict, now: float) -> None:
        from fms_server.assign import resolve_strategy
        period = float(alloc.get("opt_period_sec") or 5.0)
        last = self._replan_at.get(site.site_id, 0.0)
        urgent = any(j.status == JobStatus.PENDING and j.priority >= 5 and _epoch(j.created_at) > last for j in jobs)
        if now - last < period and not urgent:
            return
        self._replan_at[site.site_id] = now
        ratio = 1.0 - float(alloc.get("reassign_threshold_pct", 10.0)) / 100.0
        limit = int(alloc.get("reassign_max", 2))
        lock_m = float(alloc.get("reassign_lock_sec", 2.0)) * ROBOT_SPEED_M_S
        for job in sorted((j for j in jobs if j.status == JobStatus.PLANNED), key=lambda j: (-j.priority, j.job_id)):
            if job.reassign_count >= limit or job.robot_id:
                continue   # 횟수 초과 또는 지정 로봇 작업
            record = self._fleet.get(job.planned_robot)
            current = self._active_job(job.planned_robot) if job.planned_robot else None
            if record is None or current is None or record.state is None:
                continue   # _dispatch_planned 가 처리한다
            if self._remaining_m(record, current) <= lock_m:
                continue   # 곧 오더를 보낸다 — 잠금
            old = self._plan_cost(job, record, current, alloc, now)
            if old is None:
                continue
            idle_robot, idle_cost = self._idle_cost(job, site, alloc, now)
            taken = {j.planned_robot for j in self._planned_jobs()}
            best = (idle_cost, idle_robot, True) if idle_robot else None
            for other, cur in self._busy_candidates(job, site, taken):
                cost = self._plan_cost(job, other, cur, alloc, now)
                if cost is not None and (best is None or cost < best[0]):
                    best = (cost, other.robot_id, False)
            if best is None or best[0] > old * ratio:
                continue
            cost, robot_id, idle = best
            self._event("job.replanned", job, "info", from_robot=job.planned_robot, to_robot=robot_id,
                        old_cost=round(old, 3), new_cost=round(cost, 3))
            for recorder in self.assignment_recorders:
                try:
                    recorder(job, robot_id, [robot_id, job.planned_robot],
                             {robot_id: {"total": round(cost, 3)}, job.planned_robot: {"total": round(old, 3)}},
                             strategy=resolve_strategy(alloc.get("allocator")),
                             trigger_kind="REASSIGN_URGENT" if urgent else "REASSIGN_OPT")
                except Exception:
                    log.exception("배정 근거 기록 실패: %s", job.job_id)
            if idle:
                self._release_plan(job, f"재배치: 비어 있는 {robot_id} 가 더 싸다", count=True)
                try:
                    self.dispatch(job.job_id, robot_id)
                except JobError as exc:
                    job.error = str(exc)
                    self._store.save(job)
            else:
                job.planned_robot, job.planned_cost = robot_id, cost
                job.reassign_count += 1
                job.planned_at = _now_iso()
                job.touch()
                self._store.save(job)

    # -- OPT 할당 전략 (FR-S-23, 설계서 6.2-27 그림 6.32) ---------------------------
    # 사전 배정(preassign)이 켜진 OPT 현장에서 _replan·_preassign 대신 쓴다. opt_period_sec 마다(우선순위 5 작업이 새로 오면
    # 바로) PENDING 작업과 바꿀 수 있는 PLANNED 작업, 작업 중·비어 있는 로봇을 모아 allocator_opt.solve 로 로봇별 순서를 푼다.
    # 로봇마다 순서의 첫 작업만 반영한다: 비어 있는 로봇이면 바로 오더, 작업 중이면 PLANNED (로봇당 1건).
    # 이미 PLANNED 인 작업을 다른 로봇으로 옮기는 것은 COST 재배치와 같은 조건(임계 비율·횟수)을 지킨다.
    # 비용 비교는 OPT 의 예상 완료 시각(초)으로 한다. 해가 없으면(시간 초과·ortools 없음) 그 주기는 COST 로 계산한다.

    def _opt_plan(self, site, jobs: list, alloc: dict, now: float) -> bool:
        """True: 이번 tick 은 OPT 가 처리했다 (주기 전이거나 풀 것이 없을 때 포함). False: COST 로 대신 계산할 것."""
        from fms_server import allocator_opt
        period = float(alloc.get("opt_period_sec") or 5.0)
        last = self._replan_at.get(site.site_id, 0.0)
        urgent = any(j.status == JobStatus.PENDING and j.priority >= 5 and _epoch(j.created_at) > last for j in jobs)
        if now - last < period and not urgent:
            return True
        if not allocator_opt.available():
            if site.site_id not in self._opt_warned:
                self._opt_warned.add(site.site_id)
                log.warning("OPT 전략이지만 ortools 가 설치돼 있지 않다 — COST 로 대체: %s", site.site_id)
            return False   # 풀 수 없다 — 이번 tick 은 COST (_replan_at 은 아직 안 바꿨다)
        self._replan_at[site.site_id] = now
        inputs = self._opt_inputs(site, jobs, alloc, now)
        if inputs is None:
            return True   # 맡길 작업이나 로봇이 없다
        # 풀이는 락 밖에서 (allocate_pending → _solve_opt_requests). 같은 현장의 이전 요청은 새 것으로 바꾼다.
        self._opt_requests[site.site_id] = (inputs, alloc, urgent, last)
        return True

    def _solve_opt_requests(self) -> None:
        """_opt_plan 이 남긴 풀이 요청을 락 밖에서 풀고, 락을 다시 잡아 반영한다. 해가 없으면 그 현장은 COST 로 계산한다."""
        from fms_server import allocator_opt
        with self._lock:
            requests, self._opt_requests = self._opt_requests, {}
        for site_id, ((robots, opt_jobs, tmat, info), alloc, urgent, last) in requests.items():
            plan = allocator_opt.solve(robots, opt_jobs, tmat, limit_s=float(alloc.get("opt_limit_sec") or 1.0))
            with self._lock:
                # 풀이 동안 바뀐 작업은 저장소의 지금 객체로 본다 (사라진 작업은 뺀다)
                fresh = {}
                for job_id in info["jobs"]:
                    try:
                        fresh[job_id] = self._store.get(job_id)
                    except Exception:
                        continue
                info["jobs"] = fresh
                if plan is not None:
                    plan_first = plan.first_jobs()
                    if all(job_id in fresh for job_id in plan_first.values()):
                        self._apply_opt_plan(plan, info, alloc, urgent)
                        continue
                    log.info("OPT 풀이 중 작업이 바뀌어 이번 결과는 버린다: %s", site_id)
                    self._replan_at[site_id] = last   # 다음 tick 에 다시 푼다
                    continue
                log.info("OPT 제한 시간 안에 해 없음 — 이번 주기는 COST: %s", site_id)
                self._replan_at[site_id] = last   # _replan 이 이번 주기에 돌게 되돌린다
                try:
                    site = self._registry.get_site(site_id)
                except Exception:
                    continue
                if site.allocation_blocked:
                    continue
                jobs = [j for j in self._store.list() if j.site_id == site_id
                        and j.status in (JobStatus.PENDING, JobStatus.PLANNED)]
                self._replan(site, jobs, alloc, time.time())
                self._preassign(site, jobs, alloc, time.time())

    def _opt_inputs(self, site, jobs: list, alloc: dict, now: float):
        """solve 입력 (robots, jobs, tmat, info). 맡길 작업이나 로봇이 없으면 None. 거리는 같은 맵 직선 근사."""
        from fms_server.allocator_opt import MAX_JOBS, OptJob, OptRobot
        from fms_server.assign import eligible
        limit = int(alloc.get("reassign_max", 2))
        lock_m = float(alloc.get("reassign_lock_sec", 2.0)) * ROBOT_SPEED_M_S
        planned = {j.planned_robot: j for j in self._planned_jobs() if j.site_id == site.site_id}
        robots, start_of, info = [], {}, {"robots": {}, "jobs": {}}
        movable: list = []
        for record in self._fleet.all():
            rid = record.robot_id
            assignment = site.robots.get(rid)
            if (assignment is None or rid in self._quarantine or record.state is None or not assignment.in_service
                    or record.liveness(self._fleet.stale_after) != RobotLiveness.ONLINE
                    or site.paused_for(assignment.map_id)):
                continue
            current = self._active_job(rid)
            have = planned.get(rid)
            if have is not None:
                if (have.reassign_count >= limit or have.robot_id or current is None
                        or self._remaining_m(record, current) <= lock_m):
                    continue   # 고정된 사전 배정 (횟수 초과·지정 로봇·잠금) — 이 로봇은 이번 계획에서 뺀다
                movable.append(have)
            if current is None:
                if not record.available_for_job(self._fleet.stale_after):
                    continue
                ready, pos = 0.0, (assignment.map_id, record.state.pose.x, record.state.pose.y)
            else:
                if current.system or current.status == JobStatus.CANCELING or not current.resolved_steps:
                    continue
                end = current.resolved_steps[-1]
                ready = self._remaining_m(record, current) / ROBOT_SPEED_M_S
                pos = (end["map_id"], end["pose"]["x"], end["pose"]["y"])
            robots.append(OptRobot(rid, ready))
            start_of[rid] = pos
            info["robots"][rid] = {"record": record, "assignment": assignment, "idle": current is None,
                                   "ready": ready}
        if not robots:
            return None
        pool = [j for j in jobs if j.status == JobStatus.PENDING and j.auto_assign and not j.system and j.resolved_steps
                and not ((_epoch(j.not_before) or 0) > now) and j.job_id not in self._route_backoff
                and not self._inbound_full(j, int(alloc.get("default_max_inbound") or 0))]
        pool += [j for j in movable if j.resolved_steps]
        pool = sorted(pool, key=lambda j: (-j.priority, j.created_at, j.job_id))[:MAX_JOBS]
        if not pool:
            return None
        policy = self._policy(site.site_id)
        opt_jobs, start, between = [], {}, {}

        def seconds(a, b):
            return math.hypot(a[1] - b[1], a[2] - b[2]) / ROBOT_SPEED_M_S

        for job in pool:
            steps = job.resolved_steps
            first = (steps[0]["map_id"], steps[0]["pose"]["x"], steps[0]["pose"]["y"])
            path = sum(math.hypot(b["pose"]["x"] - a["pose"]["x"], b["pose"]["y"] - a["pose"]["y"])
                       for a, b in zip(steps, steps[1:]) if a["map_id"] == b["map_id"])
            allowed = set()
            for rid, meta in info["robots"].items():
                if job.robot_id and rid != job.robot_id:
                    continue
                if eligible(job, meta["record"], meta["assignment"], policy):
                    continue
                if start_of[rid][0] != first[0]:
                    continue   # 층을 넘는 계획은 하지 않는다
                allowed.add(rid)
                start[(rid, job.job_id)] = seconds(start_of[rid], first)
            deadline = _epoch(job.deadline)
            opt_jobs.append(OptJob(job.job_id, path / ROBOT_SPEED_M_S,
                                   None if deadline is None else deadline - now, allowed))
            info["jobs"][job.job_id] = job
        for a in pool:
            end = a.resolved_steps[-1]
            for b in pool:
                first = b.resolved_steps[0]
                if a is not b and end["map_id"] == first["map_id"]:
                    between[(a.job_id, b.job_id)] = seconds((end["map_id"], end["pose"]["x"], end["pose"]["y"]),
                                                            (first["map_id"], first["pose"]["x"], first["pose"]["y"]))
        info["start"] = start
        info["duration"] = {j.job_id: j.duration_s for j in opt_jobs}
        return robots, opt_jobs, {"start": start, "between": between}, info

    def _apply_opt_plan(self, plan, info: dict, alloc: dict, urgent: bool) -> None:
        """로봇별 첫 작업을 반영한다. 기존 PLANNED 의 이동부터, 그다음 새 배정."""
        ratio = 1.0 - float(alloc.get("reassign_threshold_pct", 10.0)) / 100.0
        trigger = "REASSIGN_URGENT" if urgent else "REASSIGN_OPT"
        robots, jobs = info["robots"], info["jobs"]

        def terms(job_id: str, robot_id: str) -> dict:
            return {robot_id: {"total": plan.completion.get(job_id, 0.0), "completion_s": plan.completion.get(job_id),
                               "late_s": plan.late.get(job_id), "objective": round(plan.objective, 3),
                               "optimal": plan.optimal, "opt": True}}

        def record(job, robot_id: str, data: dict, kind: str, ranked=None) -> None:
            for recorder in self.assignment_recorders:
                try:
                    recorder(job, robot_id, ranked or [robot_id], data, strategy="OPT", trigger_kind=kind)
                except Exception:
                    log.exception("배정 근거 기록 실패: %s", job.job_id)

        first = plan.first_jobs()
        busy_planned = {j.planned_robot for j in self._planned_jobs()}
        # 1) 기존 PLANNED 를 다른 로봇으로 (그 로봇 순서의 첫 작업일 때만)
        for robot_id, job_id in first.items():
            job = jobs[job_id]
            if job.status != JobStatus.PLANNED or job.planned_robot == robot_id:
                continue
            old_robot = job.planned_robot
            old_meta = robots.get(old_robot)
            key = (old_robot, job_id)
            if old_meta is None or key not in info["start"]:
                continue
            old = old_meta["ready"] + info["start"][key] + info["duration"][job_id]
            new = plan.completion.get(job_id)
            if new is None or new > old * ratio:
                continue   # 임계 비율만큼 줄지 않으면 그대로 둔다
            if not robots[robot_id]["idle"] and robot_id in busy_planned:
                continue   # 그 로봇에는 이미 다른 사전 배정이 있다 (로봇당 1건)
            self._event("job.replanned", job, "info", from_robot=old_robot, to_robot=robot_id,
                        old_cost=round(old, 3), new_cost=round(new, 3), strategy="OPT")
            data = terms(job_id, robot_id)
            data[old_robot] = {"total": round(old, 3)}
            record(job, robot_id, data, trigger, [robot_id, old_robot])
            busy_planned.discard(old_robot)
            if robots[robot_id]["idle"]:
                self._release_plan(job, f"재배치(OPT): 비어 있는 {robot_id} 가 더 빠르다", count=True)
                self._opt_dispatch(job, robot_id)
            else:
                job.planned_robot, job.planned_cost = robot_id, new
                job.reassign_count += 1
                job.planned_at = _now_iso()
                job.touch()
                self._store.save(job)
                busy_planned.add(robot_id)
        # 2) PENDING 작업을 새로 맡긴다
        for robot_id, job_id in first.items():
            job = jobs[job_id]
            if job.status != JobStatus.PENDING:
                continue
            if robots[robot_id]["idle"]:
                if self._opt_dispatch(job, robot_id):
                    record(job, robot_id, terms(job_id, robot_id), "ASSIGN")
                continue
            if robot_id in busy_planned:
                continue
            job.status, job.planned_robot, job.planned_cost = JobStatus.PLANNED, robot_id, plan.completion[job_id]
            job.planned_at, job.error = _now_iso(), None
            job.touch()
            self._store.save(job)
            busy_planned.add(robot_id)
            self._event("job.planned", job, planned_robot=robot_id, cost=plan.completion[job_id], strategy="OPT")
            record(job, robot_id, terms(job_id, robot_id), "ASSIGN")

    def _opt_dispatch(self, job: Job, robot_id: str) -> bool:
        try:
            self.dispatch(job.job_id, robot_id)
            return True
        except JobError as exc:
            job.error = str(exc)
            self._store.save(job)
            return False

    # -- 할당 전략 (FR-S-04) --------------------------------------------------

    def _allocation(self, site_id: str) -> tuple[str, dict]:
        """(전략, 설정 {weights, default_max_inbound, topk, use_ai_congestion, congestion_lambda}). 원본이 없거나 실패하면 GREEDY."""
        from fms_server.assign import resolve_strategy
        if self.allocation_strategy is None:
            return "GREEDY", {}
        try:
            cfg = self.allocation_strategy(site_id) or {}
        except Exception:
            log.exception("할당 전략 조회 실패 %s — GREEDY", site_id)
            return "GREEDY", {}
        return resolve_strategy(cfg.get("allocator")), cfg

    @staticmethod
    def _first_target(job: Job) -> Optional[str]:
        return next((c.target for c in job.commands if getattr(c, "target", None)), None)

    def _inbound(self, site_id: str, target: Optional[str], exclude: str) -> int:
        """target 으로 가는(명령에 target 이 있는) 진행 중 작업 수."""
        if not target:
            return 0
        return sum(1 for j in self._store.in_progress(site_id)
                   if j.job_id != exclude and any(getattr(c, "target", None) == target for c in j.commands))

    def _inbound_counts(self, site_id: str, exclude: str) -> dict:
        """target -> 그 target 으로 가는 진행 중 작업 수 (한 번에). 묶음 칸 여럿을 비교할 때 칸마다 훑지 않으려는 것이다."""
        counts: dict = {}
        for j in self._store.in_progress(site_id):
            if j.job_id == exclude:
                continue
            for target in {getattr(c, "target", None) for c in j.commands}:
                if target:
                    counts[target] = counts.get(target, 0) + 1
        return counts

    def _inbound_full(self, job: Job, limit: int) -> Optional[str]:
        """작업이 가는 location 중 진행 중 작업이 상한 이상인 곳이 있으면 이유 (설계서 FR-S-04 후보 제외 · FR-S-24).

        상한: location.max_inbound 가 있으면 그것(용도 무관), 없으면 작업 장소(스테이션·보관·버퍼)만 현장 기본 limit
        (0 이하면 제한 없음). 경유점·주차·충전소는 기본 상한을 두지 않는다.
        """
        from common.map_annotations import LocationType
        try:
            locations = self._registry.location_store(job.site_id)
        except Exception:
            return None
        for target in dict.fromkeys(getattr(c, "target", None) for c in job.commands):
            if not target:
                continue
            try:
                loc = locations.get(target)
            except LocationNotFound:
                continue
            work = (LocationType.STATION.value, LocationType.STORAGE.value, LocationType.BUFFER.value)
            cap = loc.max_inbound or (limit if loc.type in work else 0)
            if cap <= 0:
                continue
            count = self._inbound(job.site_id, target, job.job_id)
            if count >= cap:
                return f"{target} 동시 접근 상한 ({count}/{cap})"
        return None

    def _positions(self) -> list:
        """혼잡 계산용 로봇 위치 [(robot_id, map_id, x, y)]."""
        out = []
        for record in self._fleet.all():
            assignment = self._registry.assignment_for(record.robot_id)
            if record.state is None or assignment is None:
                continue
            out.append((record.robot_id, assignment.map_id, record.state.pose.x, record.state.pose.y))
        return out

    def _site_versions(self, site_id):
        """현장 맵들의 활성 버전. 바뀌면(구역 편집 등) 경로 실패 대기를 풀고 바로 다시 시도한다."""
        try:
            store = self._registry.map_store(site_id)
            return tuple((map_id, store.active_version(map_id)) for map_id in store.map_ids())
        except Exception:
            return None

    def _preempt_staging(self, job: Job, site, cache: Optional[dict] = None) -> None:
        """일반 작업 후보가 없고 대기 위치로 가는 중인 로봇만 있으면 그 시스템 작업을 취소한다.

        취소 확인(CANCELED) 뒤 다음 tick 에 이 작업이 배정된다. 한 번에 한 대만 선점한다.
        cache 는 배정 한 주기 동안 현장별 staging 작업 목록을 기억한다. 예전에는 pending 작업마다 작업 전체(이력 수천 건)를
        정렬해 대기 작업 300~500건에서 배정 한 주기가 2~5초 걸렸다 (2026-12-12 cleanroom2 에이징). 목록의 Job 은 같은 객체라
        이 주기 안의 취소(CANCELING)가 그대로 보인다.
        """
        if job.system:
            return
        cache = {} if cache is None else cache
        staging = cache.get(job.site_id)
        if staging is None:
            staging = cache[job.site_id] = [
                j for j in self._store.in_progress(job.site_id) if j.system == "staging"]
        if any(j.status == JobStatus.CANCELING for j in staging):
            return   # 이미 선점 중 — 취소 확인을 기다린다
        for candidate in sorted(staging, key=lambda j: j.job_id):
            assignment = site.robots.get(candidate.robot_id)
            if assignment is None or not assignment.in_service:
                continue
            if job.robot_id and job.robot_id != candidate.robot_id:
                continue
            if job.robot_group and job.robot_group not in assignment.groups:
                continue
            try:
                self.cancel(candidate.job_id, actor="system", reason=f"선점: {job.job_id}")
            except JobError:
                continue
            self._event("job.preempted", candidate, by=job.job_id)
            return

    @_serialized
    def tick_safety(self, now: Optional[float] = None) -> dict:
        """교착·정체 감지, 안전한 예약 회수, 유휴 로봇 비켜주기, 경로 교차 예고. 배정 루프가 1초마다 부른다."""
        now = time.time() if now is None else now
        self._confirm_lost()
        traffic = self.traffic
        analysis = traffic.analyze(now, self._ctl)
        traffic.obstacles.update(now)
        self.tick_reroute(now)
        if analysis["deadlocks"]:
            if not traffic.revoke_safe(analysis):
                self._resolve_deadlocks(analysis, now)
        # 길을 막고 선 유휴 로봇을 대기 위치로 보낸다 (자동 충전·대기 관리자가 있을 때만).
        requests, traffic.aside_requests = traffic.aside_requests, set()
        if self.battery is not None:
            for site_id, robot_id in sorted(requests):
                try:
                    self.battery.move_aside(site_id, robot_id)
                except Exception:
                    log.exception("비켜주기 실패 %s", robot_id)
        # 경로 교차 예고 (실험). 자동 일시정지는 맵 옵션 conflict_pause 가 켜져 있을 때만.
        if not getattr(self._mqtt, "connected", True):
            return analysis
        for conflict in traffic.path_conflicts(now):
            a, b = conflict["robots"]
            jobs = {rid: next((j for j in self._store.jobs_for_robot(rid)
                               if j.status in (JobStatus.ASSIGNED, JobStatus.WORKING)), None) for rid in (a, b)}
            assignment = self._registry.assignment_for(a)
            if assignment is None:
                continue
            if conflict["new"]:
                self._event("traffic.conflict", severity="warning", site_id=assignment.site_id,
                            robots=[a, b], distance=conflict["distance"])
            entry = traffic._conflicts[(a, b)]
            if entry["paused"] or not traffic.options(assignment.site_id, assignment.map_id)["conflict_pause"]:
                continue
            # 우선순위 낮은 쪽(같으면 나중에 배정된 쪽)을 잠깐 세운다.
            def rank(rid):
                job = jobs[rid]
                return (job.priority if job else -1000, -(_epoch(job.dispatched_at) or 0) if job else 0, rid)
            loser = min((a, b), key=rank)
            record = self._fleet.get(loser)
            if record is None or record.state is None or record.state.paused:
                continue
            send_instant(self._mqtt, loser, InstantActionType.PAUSE)
            entry["paused"] = loser
            self._event("traffic.conflict_pause", site_id=assignment.site_id, robot_id=loser, robots=[a, b])
        for (a, b), entry in traffic.cleared_conflicts(now):
            loser = entry.get("paused")
            if not loser:
                continue
            record = self._fleet.get(loser)
            # 그사이 운영자·현장 정지가 건 일시정지는 풀지 않는다.
            assignment = self._registry.assignment_for(loser)
            held = assignment is not None and self._registry.get_site(assignment.site_id).paused_for(assignment.map_id)
            if (record is not None and record.state is not None and record.state.paused and not held
                    and record.state.pause_source is not None and record.state.pause_source.value == "FMS"):
                send_instant(self._mqtt, loser, InstantActionType.RESUME)
        return analysis

    @_serialized
    def delete(self, job_id):
        if (any(v['job'] == job_id for v in self.traffic.data['leases'].values())
                or any(p.job_id == job_id for p in self.traffic.reservations.table.plans())):
            raise JobError("교통 예약이 남은 작업은 삭제할 수 없습니다. 로봇의 정지·퇴장을 확인하세요.")
        self._store.delete(job_id)

    # -- fleet 이벤트 (paho 스레드) --------------------------------

    @_serialized
    def _on_fleet_event(self, event: FleetEvent) -> None:
        if event.kind == "connection":
            if event.record.connection in (ConnectionState.OFFLINE, ConnectionState.CONNECTION_BROKEN):
                if LOST_CONFIRM_S <= 0:
                    self._on_robot_lost(event.robot_id, event.record.connection.value)
                else:
                    self._lost_pending.setdefault(event.robot_id, {"at": time.monotonic(),
                                                                   "connection": event.record.connection.value})
            else:
                self._lost_pending.pop(event.robot_id, None)
            return
        if event.kind != "state":
            return
        if event.robot_id in self._lost_pending and event.record.liveness(self._fleet.stale_after) == RobotLiveness.ONLINE:
            self._lost_pending.pop(event.robot_id, None)   # 끊김 소식 뒤에도 보고가 온다: 늦게 온 옛 소식
        self._detect_orphan_order(event.robot_id, event.record.state)
        self._check_quarantine(event.robot_id, event.record)
        working = [j for j in self._store.jobs_for_robot(event.robot_id)
                   if j.status in (JobStatus.ASSIGNED, JobStatus.WORKING, JobStatus.CANCELING)]
        for job in working:
            if job.plan and job.status != JobStatus.CANCELING:
                self._step_multi(job)
            else:
                self._advance(job, event.record.state)
        self.tick_traffic()

    @_serialized
    def tick_traffic(self):
        """주기 루프와 State 수신이 같은 락 아래서 허가를 갱신한다."""
        self.traffic.reconcile()
        if not getattr(self._mqtt, "connected", True):
            return
        for job in sorted(self._store.list(), key=lambda j: (j.dispatched_at or j.created_at, j.job_id)):
            if not job.traffic or job.status not in (JobStatus.ASSIGNED, JobStatus.WORKING):
                continue
            if job.traffic.get("rerouting"):
                continue   # 취소하고 다시 보내는 중이다. 낡은 오더에 허가를 더 내보내지 않는다
            if job.plan and (job.stage >= len(job.plan) or job.plan[job.stage]['t'] != 'order'):
                continue
            order = self.traffic.update(job)
            if order is not None:
                job.order_update_id = order.order_update_id
                job.order_snapshot = order.model_dump(mode="json")
                self._store.save(job)
                try:
                    self._mqtt.publish_order(order)
                except Exception as exc:
                    job.error = f"통행 허가 전송 확인 필요: {exc}"
                    self._store.save(job)

    # -- 막힌 통로 재경로 -----------------------------------------------

    @_serialized
    def _resolve_deadlocks(self, analysis: dict, now: float) -> list[str]:
        """FR-S-09: 이어지는 교착 순환마다 최저 우선순위 로봇 하나를 회피 노드(가까운 빈 주차 위치)로 보낸다.

        희생 로봇은 점유 존 밖에서 기다리는(존 예약이 없는) 단일 맵 ZONE 작업만 고른다 — 존 안의 로봇은 퇴장
        증거 없이 오더를 바꾸지 않는다. 오더를 취소한 뒤 재경로와 같은 길(`_continue_reroute`)로 회피 노드를 앞에
        넣은 새 오더를 보낸다. 우선순위가 같으면 나중에 배정된(진행이 덜 된) 로봇. 보낸 로봇 목록을 돌려준다.
        """
        if not getattr(self._mqtt, "connected", True):
            return []
        from fms_server.config import settings
        traffic = self.traffic
        tried = traffic.__dict__.setdefault("deadlock_tried", {})
        sent = []
        for deadlock in analysis["deadlocks"]:
            key = frozenset(deadlock["robots"])
            if now - deadlock["since"] < DEADLOCK_RESOLVE_AFTER or now - tried.get(key, -1e9) < DEADLOCK_RESOLVE_COOLDOWN:
                continue
            tried[key] = now
            candidates = []
            for robot_id in deadlock["robots"]:
                job = next((j for j in self._store.jobs_for_robot(robot_id) if j.status == JobStatus.WORKING), None)
                pick = self._detour_candidate(job, settings.reroute_max)
                if pick is not None:
                    candidates.append((job.priority, -(_epoch(job.dispatched_at) or 0), robot_id, job, pick))
            if not candidates:
                self._event("traffic.deadlock_unresolved", severity="warning", site_id=deadlock["site_id"],
                            robots=deadlock["robots"], reason="회피 노드로 보낼 수 있는 로봇이 없다")
                continue
            _, _, robot_id, job, (done, state) = min(candidates, key=lambda c: c[:3])
            # 자원 키: "zone:{site}/{map}:{zone_id}", "wait:…:{zone_id}:{gate}", "queue:…:{zone_id}:{gate}:{n}"
            cycle_zones = frozenset(r.split(":")[2] for r in deadlock["resources"]
                                    if r.split(":")[0] in ("zone", "wait", "queue") and len(r.split(":")) > 2)
            spot = self._detour_spot(job, state, set(deadlock["robots"]), cycle_zones)
            if spot is None:
                self._event("traffic.deadlock_unresolved", job, "warning", robots=deadlock["robots"],
                            reason="빈 회피 노드(주차 위치)가 없다", detail=getattr(self, "_detour_why", ""))
                continue
            current = [(c["zone"], None if c.get("automatic") else c["gate"])
                       for c in job.traffic.get("crossings", []) if not c["done"]]
            job.traffic["rerouting"] = {"at": now, "from": done, "gates": [list(g) for g in current],
                                        "reason": "deadlock",
                                        "detour": {"x": spot["x"], "y": spot["y"], "theta": spot.get("theta", 0.0),
                                                   "name": spot["name"], "wait": DETOUR_WAIT_S}}
            self._store.save(job)
            send_instant(self._mqtt, robot_id, InstantActionType.CANCEL_ORDER)
            self._event("traffic.deadlock_resolve", job, "warning", robots=deadlock["robots"],
                        resources=deadlock["resources"], detour=spot["name"],
                        reason=f"교착 해소 — 최저 우선순위 {robot_id} 를 회피 노드 {spot['name']} 로 보낸다")
            sent.append(robot_id)
        return sent

    def _detour_candidate(self, job: Optional[Job], reroute_max: int):
        """회피 노드로 보내도 되는 작업이면 (이어받을 명령 번호, State), 아니면 None."""
        if (job is None or job.plan or not job.robot_id or not job.traffic or job.traffic.get("rerouting")
                or job.traffic.get("reservation") or job.traffic.get("roadmap") or job.reroutes >= reroute_max):
            return None
        if any(v["job"] == job.job_id and v["kind"] == "zone" for v in self.traffic.data["leases"].values()):
            return None   # 존 안에 있거나 진입 허가를 받았다
        record = self._fleet.get(job.robot_id)
        if not self.traffic.fresh(record):
            return None
        s = record.state
        if (s.order_id != job.order_id or s.paused or s.state != RobotState.BUSY
                or any(a.status == ActionStatus.RUNNING for a in s.action_states)):
            return None
        sources = job.traffic.get("sources", {})
        remaining = [job.resume_from + sources[n.node_id] for n in s.node_states if n.node_id in sources]
        return (min(remaining), s) if remaining else None

    def _detour_spot(self, job: Job, state: State, members: set[str],
                     cycle_zones: frozenset = frozenset()) -> Optional[dict]:
        """희생 로봇에서 가장 가까운 빈 주차 위치. 순환의 다른 로봇 바로 옆(1 m 안)은 뺀다.

        순환이 붙잡은 점유 존(대기 node·대기열·존 자원)을 지나야 닿는 자리도 뺀다 — 그 문을 지나야 하는 회피
        노드는 순환을 못 푼다 (cleanroom2: 문 2 서쪽에서 막힌 로봇을 문 너머 동쪽 방 주차로 보내려 했다)."""
        from fms_server import charger_pool
        assignment = self._registry.assignment_for(job.robot_id)
        if assignment is None:
            return None
        pool = charger_pool.free_parkings(self._registry, self._fleet, self._store, job.site_id, job.robot_id,
                                          robot_groups=assignment.groups, map_id=assignment.map_id)
        others = [r.state.pose for r in (self._fleet.get(m) for m in members if m != job.robot_id)
                  if r is not None and r.state is not None]
        pool = [p for p in pool if all(math.hypot(p["x"] - o.x, p["y"] - o.y) > 1.0 for o in others)
                and math.hypot(p["x"] - state.pose.x, p["y"] - state.pose.y) > 0.3]
        if not pool:
            self._detour_why = "빈 주차 위치 0곳"
            return None
        ordered = charger_pool.sort_by_distance(self._registry, job.site_id, pool, assignment.map_id,
                                                (state.pose.x, state.pose.y))
        if not cycle_zones:
            return ordered[0]
        self._detour_why = f"빈 주차 {len(pool)}곳 중 확인한 {min(len(ordered), DETOUR_CANDIDATES)}곳이 모두 순환 존을 지나거나 경로 없음"
        crossing = None
        for spot in ordered[:DETOUR_CANDIDATES]:
            try:
                gates = self.traffic.preview_gates(job, assignment.map_id, state,
                                                   [Pose(x=spot["x"], y=spot["y"], theta=spot.get("theta", 0.0))],
                                                   with_obstacles=False)
            except Exception:
                continue   # 갈 수 없는 자리
            if not {zone_id for zone_id, _ in gates} & cycle_zones:
                return spot
            if crossing is None:
                crossing = spot
        # 순환 존을 안 지나는 자리가 없으면, 경로가 있는 가장 가까운 자리를 쓴다. 희생 로봇이 대기 node 를 놓으면
        # 존 안의 로봇이 나갈 수 있다 (cleanroom2 하차 칸 B: 안쪽 로봇이 나갈 자리를 바깥 로봇의 대기 node 가 막았다).
        if crossing is not None:
            self._detour_why += " — 순환 존을 지나는 가장 가까운 자리로 대체"
        return crossing

    def tick_reroute(self, now: Optional[float] = None) -> None:
        """장애물에 막혀 서 있는 작업이 맵 전역 장애물을 피하는 다른 통로(자동문 등)로 갈 수 있으면 오더를 다시 만든다.

        로봇은 한 노드 구간 안에서만 우회하고 허가 없는 점유 존(자동문)은 벽으로 본다. 문을 지나는 길은 오더에
        진입·통과 노드 쌍을 넣어야 열리므로, FMS 가 장애물을 반영해 경로를 다시 고르고 오더를 취소 후 재전송한다.
        """
        now = time.time() if now is None else now
        if not getattr(self._mqtt, "connected", True):
            return
        from fms_server.config import settings
        from fms_server.traffic import radius as traffic_radius
        traffic = self.traffic
        for job in self._store.list():
            if job.status != JobStatus.WORKING or job.plan or not job.robot_id or not job.traffic:
                continue
            if job.traffic.get('reservation'):
                continue  # ZONE의 기존 재경로는 예약 사용권을 재작성하지 않는다. 예약 지연 처리는 #59 범위다.
            if job.traffic.get("rerouting") or job.reroutes >= settings.reroute_max:
                continue
            record = self._fleet.get(job.robot_id)
            if not traffic.fresh(record):
                continue
            s = record.state
            if (s.order_id != job.order_id or s.paused or s.state != RobotState.BUSY
                    or s.sub_state is None or s.sub_state.value != "WAITING"
                    or any(a.status == ActionStatus.RUNNING for a in s.action_states)):
                continue
            # 허가된 노드가 남아 있는데 서 있다 = FMS 가 세운 게 아니라 장애물에 막힌 것이다.
            if not any(n.released for n in s.node_states):
                continue
            motion = traffic._motion.get(job.robot_id)
            if not motion or not motion.get("waiting_since") or now - motion["waiting_since"] < settings.reroute_wait:
                continue
            if any(v["job"] == job.job_id and v["kind"] == "zone" for v in traffic.data["leases"].values()):
                continue   # 존 안에 있거나 진입 허가를 받았다. 퇴장 증거 없이 오더를 바꾸지 않는다
            if not traffic.obstacles.rects(job.site_id, job.traffic.get("map_id")):
                continue   # 등록된 장애물이 없으면 판단할 것이 없다 (등록되면 바로 판단하도록 쿨다운도 쓰지 않는다)
            # 그 장애물이 실제로 이 로봇의 길을 막고 있을 때만 (로봇끼리 막힘·허가 후 정지·다른 곳의 장애물 제외).
            blocking = traffic.obstacles.blocking(job.site_id, job.traffic.get("map_id"), s, traffic_radius(s),
                                                  self._paths_ahead(job, s))
            if not blocking:
                continue
            if now - traffic.reroute_tried.get(job.job_id, 0) < 60.0:
                continue
            traffic.reroute_tried[job.job_id] = now
            try:
                self._try_reroute(job, s, now, blocking)
            except Exception:
                log.exception("재경로 판단 실패 %s", job.job_id)

    @staticmethod
    def _paths_ahead(job: Job, state: State) -> list[list[tuple[float, float]]]:
        """로봇 앞 경로 후보: 로봇이 보고한 남은 경유점(local_path), 아직 도달하지 않은 오더 노드 순서."""
        start = (state.pose.x, state.pose.y)
        paths = []
        if state.local_path:
            paths.append([start] + [(p.x, p.y) for p in state.local_path])
        positions = {n["node_id"]: (n["position"]["x"], n["position"]["y"])
                     for n in (job.order_snapshot or {}).get("nodes", []) if n.get("position")}
        ahead = [positions[n.node_id] for n in sorted(state.node_states, key=lambda n: n.sequence_id)
                 if n.node_id in positions]
        if ahead:
            paths.append([start] + ahead)
        return paths

    def _try_reroute(self, job: Job, state: State, now: float, blocking=()) -> None:
        assignment = self._registry.assignment_for(job.robot_id)
        if assignment is None:
            return
        resolved = job.resolved_steps or resolve_steps(job.commands, job.site_id, self._registry)
        # 남은 명령: 로봇이 보고한 "아직 도달하지 않은 노드" 중 원래 명령에 해당하는 것의 첫 번호부터.
        sources = job.traffic.get("sources", {})
        remaining = [job.resume_from + sources[n.node_id] for n in state.node_states if n.node_id in sources]
        if not remaining:
            return
        done = min(remaining)
        positions = [Pose(**step["pose"]) for step in resolved[done:]]
        try:
            gates = self.traffic.preview_gates(job, assignment.map_id, state, positions, with_obstacles=True)
        except Exception as exc:   # 존 안에서 출발하는 경우 등 — 지금은 바꾸지 않는다
            log.info("재경로 판단 보류 %s: %s", job.job_id, exc)
            return
        current = [(c["zone"], None if c.get("automatic") else c["gate"])
                   for c in job.traffic.get("crossings", []) if not c["done"]]
        if gates == current:
            return   # 장애물을 피하는 다른 통로가 없다. 로봇이 스스로 기다리거나 돌아가거나 장애물이 풀리길 기다린다
        job.traffic["rerouting"] = {"at": now, "from": done, "gates": [list(g) for g in gates]}
        self._store.save(job)
        send_instant(self._mqtt, job.robot_id, InstantActionType.CANCEL_ORDER)
        log.info("재경로: %s 현재 %s -> %s", job.job_id, current, gates)
        self._event("traffic.reroute", job, "warning",
                    reason="맵 전역 장애물에 막힘 — 다른 통로로 오더를 다시 만든다",
                    from_gates=[list(g) for g in current], to_gates=[list(g) for g in gates],
                    obstacles=len(self.traffic.obstacles.rects(job.site_id, assignment.map_id)),
                    blocking=[list(b) for b in blocking])

    def _continue_reroute(self, job: Job, state: State) -> None:
        """취소가 확인되면 같은 작업을 새 order_id 로 다시 보낸다. 취소가 안 먹으면 포기하고 원래 오더를 이어 간다."""
        rr = job.traffic["rerouting"]
        now = time.time()
        if (state.order_id is None and state.timestamp >= rr["at"] and abs(state.velocity) < 0.01
                and state.state in (RobotState.IDLE, RobotState.CHARGING)):
            if now - rr["at"] > 90.0:
                job.traffic.pop("rerouting", None)
                self._finish(job, JobStatus.FAILED, "재경로 오더를 보내지 못했다")
                return
            self._reissue(job, rr)
        elif now - rr["at"] > 30.0 and state.order_id == job.order_id:
            job.traffic.pop("rerouting", None)
            self._store.save(job)
            self._event("traffic.reroute_abort", job, "warning", reason="오더 취소가 확인되지 않아 원래 오더를 유지한다")

    def _reissue(self, job: Job, rr: dict) -> None:
        saved = (job.order_id, job.done_commands, job.reroutes, job.resume_from, job.status)
        leases = self.traffic.data["leases"]
        # 낡은 오더의 대기 node·대기열 예약은 새 오더가 다시 잡는다. 점유 존 예약은 이 지점에 오기 전에 걸러진다.
        for key in [k for k, v in leases.items() if v["job"] == job.job_id and v["kind"] in ("wait", "queue")]:
            del leases[key]
        self.traffic.save()
        job.resume_from, job.reroutes, job.status = rr["from"], job.reroutes + 1, JobStatus.PENDING
        try:
            self.dispatch(job.job_id, job.robot_id)
        except JobError as exc:
            job.order_id, job.done_commands, job.reroutes, job.resume_from, job.status = saved
            log.debug("재경로 재전송 대기 %s: %s", job.job_id, exc)   # 다음 State 에서 다시 시도한다
            return
        self._event("traffic.reroute_done", job, order_id=job.order_id, resume_from=job.resume_from)

    def _advance(self, job: Job, state: Optional[State]) -> None:
        if state is None:
            return

        if job.status == JobStatus.CANCELING:
            # 취소 요청 이전의 상태로 예약을 풀지 않는다. 수신 확인 전에는 재배정하지 않는다.
            if (state.order_id is None and state.timestamp >= datetime.fromisoformat(job.updated_at).timestamp()
                    and state.state in (RobotState.IDLE, RobotState.CHARGING)):
                self._finish(job, JobStatus.CANCELED, None)
            return

        if job.traffic.get("rerouting"):
            self._continue_reroute(job, state)
            if job.traffic.get("rerouting"):
                return

        fatal = [e for e in state.errors if e.level == ErrorLevel.FATAL]
        if fatal:
            self._fault(job, "; ".join(e.error_type for e in fatal))
            return

        if state.order_id == job.order_id:
            # 로봇이 우리 오더를 물었다. 진행률 갱신.
            first_ack = not job.acknowledged
            job.acknowledged = True
            job.status = JobStatus.WORKING
            done = 0
            action_status = {a.action_id: a.status for a in state.action_states}
            nodes = (job.order_snapshot or {}).get("nodes", [])
            # 새 오더의 첫 노드에 닿기 전에는 last_node_* 가 이전 오더의 값이다. 이번 오더의 노드일 때만 번호를 비교한다.
            reached_any = state.last_node_id in {n["node_id"] for n in nodes}
            for node in nodes:
                if node.get("action"):
                    if action_status.get(node["action"]["action_id"]) != ActionStatus.FINISHED:
                        break
                elif not (state.last_node_id == node["node_id"] or
                          (reached_any and state.last_node_sequence_id > node["sequence_id"])):
                    break
                if not job.traffic or node["node_id"] in job.traffic["sources"]:
                    done += 1
            if first_ack:
                self._store.save(job)
                self._event("job.working", job)
            done += job.resume_from
            if done != job.done_commands:
                before, job.done_commands = job.done_commands, done
                job.touch()
                self._store.save(job)
                self._commands_done(job, before)
            return

        if job.acknowledged:
            # 우리 order_id 를 봤었는데 지금은 비었다/딴 오더다.
            if state.order_id is not None:
                self._finish(job, JobStatus.FAILED, "로봇이 다른 오더로 전환됨")
            elif state.state == RobotState.ERROR:
                self._fault(job, "로봇이 ERROR 상태")
            elif state.state in (RobotState.IDLE, RobotState.CHARGING):
                before, job.done_commands = job.done_commands, len(job.commands)
                self._commands_done(job, before)   # 진행률에 안 잡힌 마지막 명령까지 (FR-S-19)
                self._finish(job, JobStatus.SUCCESS, None)

    # -- 장애 재배정 (FR-S-10) -------------------------------------------
    # 12/5 팀장 결정: 연결 끊김(OFFLINE·LWT)·오류(ERROR·FATAL)만 복제해 재배정한다. STALE(보고 지연)·수신 불명확·
    # 운영자 취소는 복제하지 않는다. 복제 뒤 원래 로봇은 옛 오더를 CANCEL 하고 취소 확인(orderId 비움) 전까지 배정 제외.

    def _confirm_lost(self) -> None:
        """유예가 지난 끊김을 장애로 확정한다 (tick_safety, 1초). FMS 의 브로커 연결이 그사이 끊겼으면 버린다."""
        if not self._lost_pending:
            return
        now = time.monotonic()
        dropped_at = getattr(self._mqtt, "last_disconnect_mono", None)
        for robot_id, pending in list(self._lost_pending.items()):
            if not getattr(self._mqtt, "connected", True) or (dropped_at is not None and dropped_at >= pending["at"] - 0.5):
                # 브로커 재시작·FMS 쪽 단절: 로봇이 정말 죽었는지 알 수 없다. 재접속 뒤 State·connection 으로 다시 판단하고,
                # 보고가 끝내 없으면 STALE(복제 없음, robot_offline 알림)로 남는다
                del self._lost_pending[robot_id]
                log.warning("%s 끊김(%s)은 FMS 브로커 연결이 끊긴 때라 장애로 보지 않는다", robot_id, pending["connection"])
                self._event("robot.disconnect_ignored", None, "warning", site_id=self._site_of(robot_id),
                            robot_id=robot_id, connection=pending["connection"], reason="broker")
                continue
            if now - pending["at"] < LOST_CONFIRM_S:
                continue
            del self._lost_pending[robot_id]
            record = self._fleet.get(robot_id)
            if record is not None and record.liveness(self._fleet.stale_after) in (RobotLiveness.LOST, RobotLiveness.OFFLINE):
                self._on_robot_lost(robot_id, pending["connection"])

    def _on_robot_lost(self, robot_id: str, connection: str) -> None:
        for job in self._store.jobs_for_robot(robot_id):
            if job.status in (JobStatus.ASSIGNED, JobStatus.WORKING):
                self._fault(job, f"로봇 연결 끊김 ({connection})")

    def _fault(self, job: Job, reason: str) -> None:
        """로봇 장애로 작업을 끝낸다: 원래 작업 FAILED(사유) + 복제 PENDING(retry_of) 또는 적재 후 장애 복구 대기."""
        robot_id, order_id = job.robot_id, job.order_id
        loaded = self._loaded(job)
        clone = None
        if job.system is None and loaded is None:
            # 종료 리스너(미션 상태)가 볼 수 있게 복제를 먼저 만든다. 같은 락 안이라 아직 배정되지 않는다.
            try:
                clone = self._store.create(
                    job.site_id, [c.to_dict() for c in job.commands], auto_assign=True,
                    resolved_steps=job.resolved_steps, preset_name=job.preset_name, priority=job.priority,
                    not_before=job.not_before, deadline=job.deadline, robot_group=job.robot_group,
                    retry_of=job.job_id, external_id=job.external_id)
            except JobError as exc:
                log.warning("장애 재배정 복제 실패 %s: %s", job.job_id, exc)
        if job.plan:
            self._fail_multi(job, reason)
        else:
            self._finish(job, JobStatus.FAILED, reason)
        if robot_id:
            self._quarantine[robot_id] = {"order_id": order_id, "job_id": job.job_id, "last_cancel": 0.0}
        if clone is not None:
            log.info("장애 재배정: %s -> %s (%s)", job.job_id, clone.job_id, reason)
            self._event("job.reassigned", job, "warning", new_job_id=clone.job_id, reason=reason)
        elif loaded is not None and robot_id:
            container, target = loaded
            self._pending_drop[robot_id] = {"job_id": job.job_id, "container": container, "target": target}
            self._event("job.fault_loaded", job, "warning", container_id=container, target=target,
                        alert_key=job.job_id,
                        message=f"{robot_id} 가 {container} 를 실은 채 장애 ({reason}) — 복귀하면 {target} 로 내려놓는다,"
                                " 움직일 수 없으면 운영자 확인 필요")

    def bail_for_charge(self, job: Job, reason: str) -> None:
        """배터리 위험으로 서 있는 로봇의 작업을 반납한다 (자동 충전 tick 이 부른다, 코디네이터 락 안).

        장애 재배정과 같다: 원래 작업 FAILED + 복제 PENDING, 실었으면 적재 후 장애 복구 대기. 로봇은 옛 오더 취소 확인 뒤
        가용이 되고, 그때 자동 충전이 충전소로 보낸다. 2026-12-12 cleanroom2 에이징에서 대기열에 선 로봇들이 작업을 쥔 채
        충전하러 못 가고 배터리가 바닥났다.
        """
        if job.status not in (JobStatus.ASSIGNED, JobStatus.WORKING):
            return
        if job.robot_id:
            send_instant(self._mqtt, job.robot_id, InstantActionType.CANCEL_ORDER)
        self._event("charge.bail", job, "warning", reason=reason)
        self._fault(job, reason)

    @staticmethod
    def _loaded(job: Job):
        """PICK 을 마치고 DROP 전에 장애가 났으면 (컨테이너, 내려놓을 곳)."""
        held = None
        for index, command in enumerate(job.commands[:job.done_commands]):
            if command.kind == "pickup":
                held = (command.params or {}).get("payload_id") or ""
            elif command.kind == "drop":
                held = None
        if held is None:
            return None
        target = next((c.target for c in job.commands[job.done_commands:] if c.kind == "drop"), None)
        return (held, target) if target else None

    def _job_of_order(self, order_id: str) -> Optional[Job]:
        """오더 id 의 작업 (job_id, job_id-r1 재경로, 다층 stage 접미사)."""
        candidate = order_id
        for _ in range(3):
            try:
                return self._store.get(candidate)
            except (JobNotFound, JobError):
                pass
            if "-" not in candidate:
                return None
            candidate = candidate.rsplit("-", 1)[0]
        return None

    def _detect_orphan_order(self, robot_id: str, state) -> None:
        """로봇이 이 FMS 가 그 로봇에 맡긴 적 없는(이미 실패·재배정된) 작업의 오더를 실행 중이면 취소하고 배정에서 뺀다.

        장애 재배정 뒤 배정 제외(_quarantine)는 메모리에만 있어 FMS 가 재시작하면 사라진다. 그 뒤 통신이 돌아온 원래 로봇은
        옛 오더를 계속 실행해 복제 작업과 같은 일을 두 로봇이 한다 (QA D-02). jobs.json 의 작업 상태로 다시 판단한다.
        작업을 찾지 못하는 오더(수동 send_order 등)와 성공·취소로 끝난 작업의 오더는 건드리지 않는다."""
        if state is None or not state.order_id or robot_id in self._quarantine or state.order_id.endswith("-ai-probe"):
            return
        job = self._job_of_order(state.order_id)
        if job is None:
            return
        mine = job.robot_id == robot_id and job.status in (JobStatus.ASSIGNED, JobStatus.WORKING, JobStatus.CANCELING)
        if mine or job.status in (JobStatus.SUCCESS, JobStatus.CANCELED):
            return
        log.warning("로봇 %s 가 맡지 않은 작업 %s(%s, 담당 %s)의 오더 %s 를 실행 중 — 취소하고 배정 제외",
                    robot_id, job.job_id, job.status.value, job.robot_id, state.order_id)
        self._quarantine[robot_id] = {"order_id": state.order_id, "job_id": job.job_id, "last_cancel": 0.0}
        self._event("robot.orphan_order", None, "warning", site_id=self._site_of(robot_id), robot_id=robot_id,
                    job_id=job.job_id, order_id=state.order_id, job_status=job.status.value, owner=job.robot_id)

    def _check_quarantine(self, robot_id: str, record) -> None:
        q = self._quarantine.get(robot_id)
        state = record.state if record is not None else None
        if state is None:
            return
        if q is None:
            # 오더 정리 때 아직 움직일 수 없었던 적재 로봇: 오류가 풀리면 그때 내려놓는다
            pending = self._pending_drop.get(robot_id)
            if pending is not None and state.order_id is None and self._healthy(state):
                self._drop_only(robot_id, pending)
            return
        if state.order_id is not None:
            if state.order_id == q["order_id"] or state.order_id.startswith(q["job_id"] + "-"):
                now = time.time()
                if now - q["last_cancel"] >= 2.0 and getattr(self._mqtt, "connected", True):
                    send_instant(self._mqtt, robot_id, InstantActionType.CANCEL_ORDER)
                    q["last_cancel"] = now
                    log.info("복귀 로봇 %s 의 옛 오더 %s 취소 요청", robot_id, state.order_id)
            return   # 오더가 비워질 때까지 배정 제외
        del self._quarantine[robot_id]
        log.info("복귀 로봇 %s 옛 오더 정리 확인 — 배정 대상으로 복귀", robot_id)
        self._event("robot.fault_cleared", None, site_id=self._site_of(robot_id), robot_id=robot_id,
                    job_id=q["job_id"])
        pending = self._pending_drop.get(robot_id)
        if pending is not None and self._healthy(state):
            self._drop_only(robot_id, pending)

    @staticmethod
    def _healthy(state) -> bool:
        return state.state != RobotState.ERROR and not any(e.level == ErrorLevel.FATAL for e in state.errors)

    def _drop_only(self, robot_id: str, pending: dict) -> None:
        """적재 후 장애에서 돌아온 로봇에 원래 목적지로 내려놓는 작업 (같은 로봇 지정, retry_of = 원 작업)."""
        try:
            original = self._store.get(pending["job_id"])
            commands = [{"type": "drop", "target": pending["target"], "duration": 5,
                         "params": {"payload_id": pending["container"]} if pending["container"] else {}}]
            resolved = resolve_steps([_parse_command(c) for c in commands], original.site_id, self._registry)
            job = self._store.create(original.site_id, commands, robot_id, auto_assign=True, resolved_steps=resolved,
                                     priority=original.priority, retry_of=original.job_id)
        except Exception as exc:
            log.warning("DROP_ONLY 작업 생성 실패 (%s): %s", robot_id, exc)
            return
        del self._pending_drop[robot_id]
        log.info("DROP_ONLY %s: %s 의 %s -> %s", job.job_id, robot_id, pending["container"], pending["target"])
        self._event("job.drop_only", job, from_job_id=original.job_id, container_id=pending["container"])

    def _site_of(self, robot_id: str) -> Optional[str]:
        assignment = self._registry.assignment_for(robot_id)
        return assignment.site_id if assignment is not None else None

    def quarantined(self) -> dict:
        """배정 제외 중인 로봇 (관측·시험용)."""
        return {rid: dict(q) for rid, q in self._quarantine.items()}

    def _finish(self, job: Job, status: JobStatus, error: Optional[str]) -> None:
        job.status = status
        job.error = error
        self.traffic.end_wait(job, status.value)   # 대기 중 끝난 작업의 대기 구간을 닫는다
        if job.plan:
            self._release_elevators(job)
        job.touch()
        self._store.save(job)
        log.info("job %s -> %s%s", job.job_id, status.value, f" ({error})" if error else "")
        self._event(f"job.{status.value}", job,
                    "error" if status == JobStatus.FAILED else "info", error=error,
                    duration=self._since(job.dispatched_at),
                    done_commands=job.done_commands, total_commands=len(job.commands))
        self._resolve_dependents(job)
        self._notify_finished(job)
