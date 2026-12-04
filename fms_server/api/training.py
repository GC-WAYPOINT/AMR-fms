"""AI 학습 실행 시작·조회·진행 보고 API."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from fms_server.training import TrainingRunError, TrainingRunNotFound


router = APIRouter(prefix="/api/v1/ai/training-runs", tags=["ai-training"])


class TrainingStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    model_name: str = Field(min_length=1, max_length=128)
    dataset_sha256: str = Field(min_length=64, max_length=64)
    total_epochs: int = Field(gt=0, le=1_000_000)
    params: dict = Field(default_factory=dict)


class TrainingProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    epoch: int = Field(ge=0)
    status: str = "running"
    metrics: dict = Field(default_factory=dict)
    message: str | None = Field(default=None, max_length=2000)


def _call(fn):
    try:
        return fn()
    except TrainingRunNotFound as exc:
        raise HTTPException(404, str(exc)) from None
    except TrainingRunError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("")
def start_training(body: TrainingStart, request: Request):
    return _call(lambda: request.app.state.training.create(**body.model_dump()))


@router.get("")
def list_training(request: Request, kind: str | None = None,
                  limit: int = Query(default=100, ge=1, le=1000)):
    return {"runs": request.app.state.training.list(kind=kind, limit=limit)}


@router.post("/cleanup")
def cleanup_training(request: Request,
                     stale_after_s: float = Query(default=3600.0, gt=0, le=31_536_000)):
    cleaned = _call(lambda: request.app.state.training.cleanup_stale(stale_after_s=stale_after_s))
    return {"cleaned": cleaned, "count": len(cleaned)}


@router.get("/{run_id}")
def get_training(run_id: str, request: Request):
    return _call(lambda: request.app.state.training.get(run_id))


@router.patch("/{run_id}/progress")
def report_progress(run_id: str, body: TrainingProgress, request: Request):
    return _call(lambda: request.app.state.training.update(run_id, **body.model_dump()))
