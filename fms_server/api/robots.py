"""로봇 레지스트리 REST + WebSocket 라우터.

    GET  /api/v1/robots            전체 목록 + 요약
    GET  /api/v1/robots/{id}       한 대 상세
    POST /api/v1/robots/{id}/init-position   위치 힌트 (INIT_POSITION 즉시명령 발행)
    POST /api/v1/robots/{id}/pause           원격 일시정지 (PAUSE)
    POST /api/v1/robots/{id}/resume          재개 (RESUME). FMS 가 건 일시정지만 풀 수 있다 (아니면 409)
    POST /api/v1/robots/{id}/reset-error     오류 해제 (RESET_ERROR)
    POST /api/v1/robots/{id}/actions         로봇 명령 (API-065): PAUSE·RESUME·EMERGENCY_STOP·RELEASE_ESTOP·RESET_ERROR.
                                             202 {action_id, robot_id, action, accepted_at}. 위 개별 경로와 달리
                                             ONLINE 이 아니면 409(ERR-4004), 이미 같은 상태면 409(ERR-4007)
    POST /api/v1/robots/{id}/faults          장애 주입·해제 (API-067, FR-A-22, admin). 202 {fault_id, fault, action_id, cleared}.
                                             ONLINE 이 아니면 409(ERR-4004), state 를 못 받았으면 404(ERR-3003), 값 오류 422
    GET  /api/v1/robots/faults               진행 중 점진 이상 주입 목록 (장애 주입 화면 SC-A16, admin)
    WS   /api/v1/robots/stream     스냅샷 1회 + 이후 변경 이벤트 스트림

오더 발행은 job API(api/jobs.py)가 한다.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from common.schemas import InstantActionType, PauseSource, RobotState
from fms_server.fleet import RobotLiveness
from fms_server.mqtt_client import send_instant

from fms_server.api.views import FleetView, RobotView, build_robot_view

log = logging.getLogger("fms.api.robots")

router = APIRouter(prefix="/api/v1", tags=["robots"])


@router.get("/robots", response_model=FleetView)
def list_robots(request: Request) -> FleetView:
    return FleetView.from_fleet(request.app.state.fleet, request.app.state.sites)


@router.get("/robots/faults")
def list_faults(request: Request):
    """진행 중 점진 이상 주입 (FR-A-22). remaining_sec 은 지속 시간이 있을 때만."""
    return {"faults": request.app.state.faults.active()}


@router.get("/robots/{robot_id}", response_model=RobotView)
def get_robot(robot_id: str, request: Request):
    fleet = request.app.state.fleet
    record = fleet.get(robot_id)
    if record is None:
        return JSONResponse(status_code=404, content={"detail": f"로봇 {robot_id} 를 모른다"})
    return build_robot_view(record, fleet, request.app.state.sites)


class InitPositionRequest(BaseModel):
    x: float
    y: float
    theta: float = Field(default=0.0, description="rad")


@router.post("/robots/{robot_id}/init-position")
def init_position(robot_id: str, body: InitPositionRequest, request: Request):
    """
    위치 힌트를 보낸다. 로봇은 그 근처에서 스캔 매칭으로 정밀 위치를 잡고 State.localization 으로
    결과를 알린다 (이 응답은 발행 여부뿐이다). 힌트는 로봇이 지금 보고한 맵(map_id) 좌표로 본다 —
    로봇이 맵을 갈아타는 중이면 로봇이 이 힌트를 무시한다.
    """
    record = request.app.state.fleet.get(robot_id)
    if record is None or record.state is None:
        return JSONResponse(status_code=404, content={"detail": f"로봇 {robot_id} 의 state 를 아직 못 받았다"})
    params: dict[str, float | str | bool] = {"x": body.x, "y": body.y, "theta": body.theta}
    if record.state.map_id:
        params["map_id"] = record.state.map_id
    send_instant(request.app.state.mqtt, robot_id, InstantActionType.INIT_POSITION, params)
    log.info("위치 힌트 -> %s (%.2f, %.2f, %.2f)", robot_id, body.x, body.y, body.theta)
    return {"robot_id": robot_id, "sent": True, "params": params}


def _command(request: Request, robot_id: str, action_type: InstantActionType, check=None):
    with request.app.state.job_coordinator.lock:
        hold=request.app.state.job_coordinator.deadlocks.command_hold(robot_id,action_type.value)
    if hold:
        return JSONResponse(status_code=409,content={'detail':hold})
    record = request.app.state.fleet.get(robot_id)
    if record is None or record.state is None:
        return JSONResponse(status_code=404, content={"detail": f"로봇 {robot_id} 의 state 를 아직 못 받았다"})
    if check is not None:
        problem = check(record.state)
        if problem:
            return JSONResponse(status_code=409, content={"detail": problem})
    send_instant(request.app.state.mqtt, robot_id, action_type)
    from fms_server.api.events import record as record_event
    assignment = request.app.state.sites.assignment_for(robot_id)
    record_event(request, "robot.command", robot_id=robot_id, command=action_type.value,
                 site_id=assignment.site_id if assignment else None)
    log.info("%s -> %s", action_type.value, robot_id)
    return {"robot_id": robot_id, "sent": True, "action": action_type.value}


def _site_hold(request: Request, robot_id: str):
    """이 로봇이 현장 정지·대피(pause) 범위에 있으면 그 이유."""
    registry = request.app.state.sites
    assignment = registry.assignment_for(robot_id)
    if assignment is None:
        return None
    site = registry.get_site(assignment.site_id)
    if site.paused_for(assignment.map_id):
        return "대피 중" if site.evacuating else "현장 정지 중"
    return None


@router.post("/robots/{robot_id}/pause")
def pause_robot(robot_id: str, request: Request):
    return _command(request, robot_id, InstantActionType.PAUSE)


@router.post("/robots/{robot_id}/resume")
def resume_robot(robot_id: str, request: Request):
    hold = _site_hold(request, robot_id)

    def check(state):
        if not state.paused:
            return "로봇이 일시정지 상태가 아니다"
        if state.pause_source != PauseSource.FMS:
            return "로봇에서 건 일시정지(LOCAL)는 FMS 가 풀 수 없다 — 로봇에서 해제해라"
        if hold:
            return f"{hold} — 현장 재개(또는 대피 해제) 후에 풀린다"
        return None
    return _command(request, robot_id, InstantActionType.RESUME, check)


@router.post("/robots/{robot_id}/reset-error")
def reset_error(robot_id: str, request: Request):
    return _command(request, robot_id, InstantActionType.RESET_ERROR)


class RobotActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["PAUSE", "RESUME", "EMERGENCY_STOP", "RELEASE_ESTOP", "RESET_ERROR"]
    reason: Optional[str] = Field(default=None, max_length=200, description="기록용")


def _error(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"code": code, "detail": detail})


@router.post("/robots/{robot_id}/actions", status_code=202)
def robot_action(robot_id: str, body: RobotActionRequest, request: Request):
    """
    로봇 명령 (API-065, FR-U-12·FR-U-13). 즉시 명령(MQ-02, QoS 1)을 보내고 202 를 돌려준다.
    결과는 로봇 State 로 확인한다 — 비상정지는 2초 안에 EMERGENCY 보고가 없으면 알림을 연다 (MSG-032).
    비상정지·해제 모두 오더와 교통 예약을 지우지 않는다. 해제하면 로봇이 현재 위치에서 다시 계획해
    남은 노드를 이어 가고, 교통 제어는 EMERGENCY 동안 멈췄던 통행권 확장을 다음 State 부터 다시 한다.
    """
    fleet = request.app.state.fleet
    record = fleet.get(robot_id)
    if record is None or record.state is None:
        return _error(404, "ERR-3003", f"로봇 {robot_id} 의 state 를 아직 못 받았다")
    liveness = record.liveness(fleet.stale_after)
    if liveness != RobotLiveness.ONLINE:
        return _error(409, "ERR-4004", f"로봇 {robot_id} 이(가) {liveness.value} 상태라 명령을 보낼 수 없다")
    state, action = record.state, body.action
    with request.app.state.job_coordinator.lock:
        hold=request.app.state.job_coordinator.deadlocks.command_hold(robot_id,action)
    if hold:
        return _error(409,'ERR-4007',hold)
    problem = None
    if action == "PAUSE" and state.paused:
        problem = "이미 일시정지 상태다"
    elif action == "RESUME":
        hold = _site_hold(request, robot_id)
        if not state.paused:
            problem = "로봇이 일시정지 상태가 아니다"
        elif state.pause_source != PauseSource.FMS:
            problem = "로봇에서 건 일시정지(LOCAL)는 FMS 가 풀 수 없다 — 로봇에서 해제해라"
        elif hold:
            problem = f"{hold} — 현장 재개(또는 대피 해제) 후에 풀린다"
    elif action == "EMERGENCY_STOP" and state.state == RobotState.EMERGENCY:
        problem = "이미 비상정지 상태다"
    elif action == "RELEASE_ESTOP" and state.state != RobotState.EMERGENCY:
        problem = "로봇이 비상정지 상태가 아니다"
    if problem:
        return _error(409, "ERR-4007", problem)

    params = {"reason": body.reason} if body.reason and action == "EMERGENCY_STOP" else None
    sent = send_instant(request.app.state.mqtt, robot_id, InstantActionType(action), params)
    assignment = request.app.state.sites.assignment_for(robot_id)
    site_id = assignment.site_id if assignment else None
    from fms_server.api.events import record as record_event
    record_event(request, "robot.command", robot_id=robot_id, command=action, site_id=site_id,
                 action_id=sent.action_id, reason=body.reason)
    if action == "EMERGENCY_STOP":
        alerts = getattr(request.app.state, "alerts", None)
        if alerts is not None:
            alerts.expect_estop(robot_id, site_id=site_id, action_id=sent.action_id)
    log.info("%s -> %s (%s)", action, robot_id, body.reason or "-")
    accepted = datetime.fromtimestamp(sent.timestamp, timezone.utc).isoformat(timespec="milliseconds")
    return {"action_id": sent.action_id, "robot_id": robot_id, "action": action,
            "accepted_at": accepted.replace("+00:00", "Z")}


class FaultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fault: Literal["SPEED_DEGRADE", "BATTERY_DRAIN", "POSE_NOISE", "STALL", "FATAL", "CLEAR"]
    factor: Optional[float] = Field(default=None, description="SPEED_DEGRADE 속도 배율 (0,1] · BATTERY_DRAIN 소모 배율 [1,20]")
    sigma: Optional[float] = Field(default=None, description="POSE_NOISE 위치 잡음 표준편차 m [0,5]")
    prob: Optional[float] = Field(default=None, description="STALL 움직이는 중 초당 멈출 확률 [0,1]")
    stall_sec: Optional[float] = Field(default=None, description="STALL 한 번 멈추는 시간 (초)")
    ramp_sec: Optional[float] = Field(default=None, description="램프 시간 (초, 0 = 바로 최대)")
    duration_sec: Optional[float] = Field(default=None, description="지속 시간 (초, 없거나 0 = 해제할 때까지)")
    error_type: Optional[str] = Field(default=None, description="FATAL 일 때 오류 유형 문자열 (기본 INJECTED_FATAL)")
    target: Optional[Literal["SPEED_DEGRADE", "BATTERY_DRAIN", "POSE_NOISE", "STALL"]] = Field(
        default=None, description="CLEAR 일 때 해제할 유형 (없으면 그 로봇의 점진 이상 전부)")


@router.post("/robots/{robot_id}/faults", status_code=202)
def inject_fault(robot_id: str, body: FaultRequest, request: Request):
    """
    장애 주입·해제 (API-067, FR-A-22, 설계서 6.3-20). 시험용이며 admin 권한이다.
    instant INJECT_FAULT(점진 이상 4종·FATAL) 또는 CLEAR_FAULT 를 보내고 이벤트 fault.injected / fault.cleared 를
    남긴다. 이 이벤트가 AI-3 평가 라벨의 원본이다 (`fms_server/faults.py`).
    """
    from fms_server.faults import FaultError, build_params
    fleet = request.app.state.fleet
    record = fleet.get(robot_id)
    if record is None or record.state is None:
        return _error(404, "ERR-3003", f"로봇 {robot_id} 의 state 를 아직 못 받았다")
    liveness = record.liveness(fleet.stale_after)
    if liveness != RobotLiveness.ONLINE:
        return _error(409, "ERR-4004", f"로봇 {robot_id} 이(가) {liveness.value} 상태라 장애를 주입할 수 없다")
    try:
        req = build_params(body.fault, factor=body.factor, sigma=body.sigma, prob=body.prob,
                           stall_sec=body.stall_sec, ramp_sec=body.ramp_sec, duration_sec=body.duration_sec,
                           error_type=body.error_type, target=body.target)
    except FaultError as exc:
        return _error(422, "ERR-2001", str(exc))
    from fms_server.api.events import actor_of
    assignment = request.app.state.sites.assignment_for(robot_id)
    mqtt = request.app.state.mqtt
    result = request.app.state.faults.apply(
        robot_id, req, site_id=assignment.site_id if assignment else None, actor=actor_of(request),
        send=lambda rid, kind, params: send_instant(mqtt, rid, kind, params))
    return {"robot_id": robot_id, **result}


@router.websocket("/robots/stream")
async def robots_stream(ws: WebSocket) -> None:
    broadcaster = ws.app.state.broadcaster
    await broadcaster.register(ws)
    try:
        while True:
            # 클라이언트가 보내는 건 무시한다 (순수 관측 스트림). 연결 유지용.
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        broadcaster.unregister(ws)
