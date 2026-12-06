"""시험용 장애 주입 (FR-A-22, API-067, 설계서 6.3-20 · SC-A16).

관리자(또는 실험 러너)가 로봇에 장애를 넣고 뺀다. FMS 는 즉시 명령(MQ-02)만 보내고, 실제 증상은
로봇 시뮬레이터가 만든다 (AMR-simulator robot/include/faults.hpp, SIM-10).

- 점진 이상 4종: SPEED_DEGRADE(factor 0~1, 속도 배율) · BATTERY_DRAIN(factor 1~20, 소모 배율) ·
  POSE_NOISE(sigma 0~5 m, 보고 위치 잡음) · STALL(prob 0~1, stall_sec > 0).
  공통 ramp_sec(램프) · duration_sec(지속, 없거나 0 이면 해제할 때까지). instant INJECT_FAULT 로 보낸다.
  로봇은 같은 유형을 새로 받으면 앞의 것을 덮어쓴다 — 여기서도 같은 로봇·유형의 진행 중 주입은 하나다.
- FATAL: fault 문자열(error_type, 기본 INJECTED_FATAL)로 즉시 FATAL 오류. 진행 중 목록에 두지 않는다
  (해제는 오류 해제 RESET_ERROR, API-065).
- CLEAR: instant CLEAR_FAULT. target 을 주면 그 유형만, 없으면 그 로봇의 점진 이상 전부.

주입마다 fault_id(F-0001…)를 매기고 이벤트 `fault.injected` / `fault.cleared` 를 남긴다 (설계서의
FAULT_INJECTED · FAULT_CLEARED). 이 두 이벤트가 AI-3 이상 탐지 평가 라벨(D-06)의 원본이다 — 로봇 State 에는
점진 이상을 보고하지 않는다. duration_sec 이 지나면 로봇이 스스로 풀고, FMS 는 tick 에서 `fault.cleared`
(reason=EXPIRED)를 남긴다.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

from common.schemas import InstantActionType

log = logging.getLogger("fms.faults")

GRADUAL = ("SPEED_DEGRADE", "BATTERY_DRAIN", "POSE_NOISE", "STALL")
FAULT_TYPES = GRADUAL + ("FATAL", "CLEAR")
DEFAULT_FATAL = "INJECTED_FATAL"

# 유형별 파라미터 범위 (로봇 make_gradual_fault 와 같은 규칙). (이름, 기본값, 검사, 설명)
_PARAMS = {
    "SPEED_DEGRADE": [("factor", 0.6, lambda v: 0 < v <= 1, "factor 는 0 초과 1 이하")],
    "BATTERY_DRAIN": [("factor", 3.0, lambda v: 1 <= v <= 20, "factor 는 1~20")],
    "POSE_NOISE": [("sigma", 0.3, lambda v: 0 <= v <= 5, "sigma 는 0~5 m")],
    "STALL": [("prob", 0.1, lambda v: 0 <= v <= 1, "prob 는 0~1"),
              ("stall_sec", 2.0, lambda v: v > 0, "stall_sec 는 0 보다 커야 한다")],
}


class FaultError(ValueError):
    """잘못된 주입 요청 (HTTP 422)."""


@dataclass
class ActiveFault:
    fault_id: str
    robot_id: str
    fault: str
    params: dict
    started_at: float
    ends_at: Optional[float] = None      # None = 해제할 때까지
    site_id: Optional[str] = None
    actor: Optional[str] = None

    def to_dict(self, now: Optional[float] = None) -> dict:
        d = asdict(self)
        d["remaining_sec"] = None if self.ends_at is None or now is None else max(0.0, round(self.ends_at - now, 1))
        return d


@dataclass
class _Request:
    fault: str
    params: dict = field(default_factory=dict)
    target: Optional[str] = None


def build_params(fault: str, *, factor=None, sigma=None, prob=None, stall_sec=None, ramp_sec=None,
                 duration_sec=None, error_type=None, target=None) -> _Request:
    """요청 값 검사 + 로봇에 보낼 params 조립. 틀리면 FaultError."""
    if fault not in FAULT_TYPES:
        raise FaultError(f"알 수 없는 장애 유형: {fault} (가능: {', '.join(FAULT_TYPES)})")
    given = {"factor": factor, "sigma": sigma, "prob": prob, "stall_sec": stall_sec}
    if fault == "CLEAR":
        if target is not None and target not in GRADUAL:
            raise FaultError(f"해제 대상은 점진 이상 유형이어야 한다: {target}")
        return _Request("CLEAR", {"fault": target} if target else {}, target)
    if fault == "FATAL":
        name = (error_type or DEFAULT_FATAL).strip()
        if not name or name in GRADUAL or len(name) > 64:
            raise FaultError("error_type 은 1~64자, 점진 이상 유형 이름이 아니어야 한다")
        return _Request("FATAL", {"fault": name})
    params: dict = {"fault": fault}
    allowed = {name for name, *_ in _PARAMS[fault]}
    for key, value in given.items():
        if value is not None and key not in allowed:
            raise FaultError(f"{fault} 에는 {key} 를 쓰지 않는다 (가능: {', '.join(sorted(allowed))})")
    for name, default, ok, reason in _PARAMS[fault]:
        value = given[name] if given[name] is not None else default
        if not ok(float(value)):
            raise FaultError(reason)
        params[name] = float(value)
    for name, value in (("ramp_sec", ramp_sec), ("duration_sec", duration_sec)):
        if value is None:
            continue
        if not 0 <= float(value) <= 86400:
            raise FaultError(f"{name} 는 0~86400 초")
        params[name] = float(value)
    return _Request(fault, params)


class FaultManager:
    """진행 중 주입 목록과 fault_id 발급. MQTT 발행은 send 콜백(robot_id, InstantActionType, params)."""

    def __init__(self, send: Callable, record: Callable[..., None], clock: Callable[[], float] = time.time) -> None:
        self._send = send
        self._record = record          # EventLog.record 형태: (kind, site_id=, robot_id=, actor=, severity=, **data)
        self._clock = clock
        self._lock = threading.Lock()
        self._active: dict[tuple[str, str], ActiveFault] = {}
        self._seq = 0

    def _next_id(self) -> str:
        self._seq += 1
        return f"F-{self._seq:04d}"

    def apply(self, robot_id: str, req: _Request, *, site_id: Optional[str] = None,
              actor: Optional[str] = None, send: Optional[Callable] = None) -> dict:
        """주입 또는 해제. 반환: {fault_id, fault, action_id, cleared: [...]}

        send 를 주면 그것으로 발행한다 (API 는 요청 시점의 app.state.mqtt 를 넘긴다).
        """
        send = send or self._send
        now = self._clock()
        if req.fault == "CLEAR":
            sent = send(robot_id, InstantActionType.CLEAR_FAULT, req.params or None)
            with self._lock:
                keys = [k for k in self._active if k[0] == robot_id and (req.target is None or k[1] == req.target)]
                cleared = [self._active.pop(k) for k in keys]
            for f in cleared:
                self._cleared(f, "CLEARED", actor)
            fault_id = cleared[0].fault_id if len(cleared) == 1 else None
            return {"fault_id": fault_id, "fault": "CLEAR", "action_id": sent.action_id,
                    "cleared": [f.fault_id for f in cleared]}
        sent = send(robot_id, InstantActionType.INJECT_FAULT, req.params)
        with self._lock:
            fault_id = self._next_id()
            replaced = None
            if req.fault in GRADUAL:
                duration = req.params.get("duration_sec") or 0
                f = ActiveFault(fault_id, robot_id, req.fault, dict(req.params), now,
                                now + duration if duration > 0 else None, site_id, actor)
                replaced = self._active.get((robot_id, req.fault))
                self._active[(robot_id, req.fault)] = f
        if replaced is not None:   # 로봇이 같은 유형을 덮어쓴다
            self._cleared(replaced, "REPLACED", actor)
        self._record("fault.injected", site_id=site_id, robot_id=robot_id, actor=actor, severity="warning",
                     fault_id=fault_id, fault=req.fault, params=req.params, action_id=sent.action_id)
        log.warning("장애 주입 %s %s %s", fault_id, robot_id, req.params)
        return {"fault_id": fault_id, "fault": req.fault, "action_id": sent.action_id, "cleared": []}

    def _cleared(self, f: ActiveFault, reason: str, actor: Optional[str]) -> None:
        self._record("fault.cleared", site_id=f.site_id, robot_id=f.robot_id, actor=actor,
                     fault_id=f.fault_id, fault=f.fault, reason=reason, started_at=f.started_at)
        log.info("장애 해제 %s %s %s (%s)", f.fault_id, f.robot_id, f.fault, reason)

    def active(self) -> list[dict]:
        now = self._clock()
        with self._lock:
            items = sorted(self._active.values(), key=lambda f: f.started_at)
        return [f.to_dict(now) for f in items]

    def tick(self, now: Optional[float] = None) -> None:
        """지속 시간이 끝난 주입을 목록에서 빼고 fault.cleared(EXPIRED) 를 남긴다 (allocator 1초 tick)."""
        now = self._clock() if now is None else now
        with self._lock:
            keys = [k for k, f in self._active.items() if f.ends_at is not None and f.ends_at <= now]
            expired = [self._active.pop(k) for k in keys]
        for f in expired:
            self._cleared(f, "EXPIRED", None)
