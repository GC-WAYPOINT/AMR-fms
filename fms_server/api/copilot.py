"""AI Copilot API (API-190, FR-U-21 · FR-S-26 · NFR-15). 동작·한도·보안은 docs/copilot.md."""

from __future__ import annotations

import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from fms_server.copilot import MAX_QUESTION, CopilotError, CopilotLog, ToolRunner

router = APIRouter(prefix="/api/v1/copilot", tags=["copilot"])

# 화면 문구 (설계서 MSG-151~153)
MSG_DISABLED = "Copilot이 꺼져 있습니다(COPILOT_ENABLED=false)."
MSG_FAILED = "답변을 만들지 못했습니다. 화면에서 직접 확인해 주세요."
MSG_LIMIT = "질문 한도를 넘었습니다. 잠시 후 다시 시도해 주세요."


class AskContext(BaseModel):
    model_config = ConfigDict(extra="ignore")
    screen: Optional[str] = Field(default=None, max_length=80)
    site_id: Optional[str] = Field(default=None, max_length=80)
    robot_id: Optional[str] = Field(default=None, max_length=80)
    mission_id: Optional[str] = Field(default=None, max_length=80)
    job_id: Optional[str] = Field(default=None, max_length=80)


class AskIn(BaseModel):
    question: str = Field(max_length=MAX_QUESTION)
    context: Optional[AskContext] = None

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("질문을 입력해 주세요")
        return value


@router.get("/status")
def copilot_status(request: Request) -> dict:
    """화면이 Copilot 버튼을 보일지 정한다. 키·모델 값은 내보내지 않는다."""
    settings = request.app.state.settings
    return {"enabled": bool(getattr(settings, "auth", False)) and request.app.state.copilot.enabled}


def _error(exc: CopilotError) -> HTTPException:
    message = MSG_LIMIT if exc.code == "ERR-4018" else MSG_FAILED
    return HTTPException(exc.status, {"code": exc.code, "message": message, "reason": exc.detail})


@router.post("/ask")
async def ask(body: AskIn, request: Request) -> dict:
    """API-190. OPERATOR 이상. 조회 도구만 불러 근거와 함께 답하고, 조치는 제안만 한다."""
    app = request.app
    if not getattr(app.state.settings, "auth", False):
        raise HTTPException(503, "Copilot 은 FMS_AUTH=1 로그인 사용자만 쓸 수 있다")
    identity = getattr(request.state, "api_key", None) or {}
    user_id = identity.get("user_id")
    if user_id is None:
        raise HTTPException(403, "Copilot 은 로그인한 사용자 계정으로만 쓸 수 있다 (API 키 불가)")
    copilot = app.state.copilot
    if not copilot.enabled:
        raise HTTPException(503, {"code": "MSG-151", "message": MSG_DISABLED})
    log = CopilotLog(app.state.db)
    try:
        log.check_limits(user_id)
    except CopilotError as exc:
        raise _error(exc) from None

    started = time.monotonic()
    runner = ToolRunner(app, request.headers.get("authorization", ""))
    context = body.context.model_dump(exclude_none=True) if body.context else {}
    try:
        result = await copilot.ask(runner, body.question, context)
    except CopilotError as exc:
        log.record(user_id, body.question, getattr(exc, "tool_calls", []),
                   latency_ms=int((time.monotonic() - started) * 1000), error=f"{exc.code} {exc.detail}")
        raise _error(exc) from None
    latency = int((time.monotonic() - started) * 1000)
    log.record(user_id, body.question, result.tool_calls, answer=result.answer,
               evidence=result.evidence, latency_ms=latency)
    out = result.response()
    out["latency_ms"] = latency
    return out
