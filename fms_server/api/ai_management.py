"""AI 모델·데이터셋 관리 API."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ai.dataset import DatasetError
from fms_server.model_registry import ModelNotFound, ModelRegistryError
from fms_server.policy_tuning import PolicyTuningError


router = APIRouter(prefix="/api/v1/ai", tags=["ai-management"])


class ActivateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: str


class RollbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    map_id: str | None = None


class PredictIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    features: dict


class AssignmentWeightsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    floor_penalty: float = Field(ge=0)
    battery_weight: float = Field(ge=0)
    wait_weight: float = Field(ge=0)


class TunePolicyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    samples: list[dict]
    grid: dict | None = None


def _models(fn):
    try:
        return fn()
    except ModelNotFound as exc:
        raise HTTPException(404, str(exc)) from None
    except ModelRegistryError as exc:
        raise HTTPException(422, str(exc)) from None


def _tuning(fn):
    try:
        return fn()
    except PolicyTuningError as exc:
        raise HTTPException(422, str(exc)) from None


def _reload(request: Request):
    try:
        request.app.state.models.reload()
        return request.app.state.ai.reload(request.app.state.models)
    except Exception as exc:
        raise HTTPException(422, f"AI 모델 재로드 실패: {exc}") from None


@router.get("/models")
def list_models(request: Request):
    return {"models": request.app.state.models.list()}


@router.get("/models/compare")
def compare_models(request: Request, kind: str, map_id: str | None = None):
    return request.app.state.models.compare(kind, map_id=map_id)


@router.post("/models/reload")
def reload_models(request: Request):
    return _reload(request)


@router.get("/status")
def ai_status(request: Request):
    return request.app.state.ai.status()


@router.post("/reload")
def reload_ai(request: Request):
    return reload_models(request)


@router.post("/models/activate")
def activate_model(body: ActivateIn, request: Request):
    registry = request.app.state.models
    snapshot = registry.state_snapshot()
    result = _models(lambda: registry.activate(body.model_id))
    try:
        _reload(request)
    except HTTPException:
        registry.restore_state(snapshot)
        request.app.state.ai.reload(registry)
        raise
    return result


@router.post("/models/rollback")
def rollback_model(body: RollbackIn, request: Request):
    registry = request.app.state.models
    snapshot = registry.state_snapshot()
    result = _models(lambda: registry.rollback(body.kind, map_id=body.map_id))
    try:
        _reload(request)
    except HTTPException:
        registry.restore_state(snapshot)
        request.app.state.ai.reload(registry)
        raise
    return result


@router.post("/predict/wait")
def predict_wait(body: PredictIn, request: Request):
    return request.app.state.ai.predict_wait(body.features)


@router.post("/predict/battery")
def predict_battery(body: PredictIn, request: Request):
    return request.app.state.ai.predict_soc_after(body.features)


@router.get("/sites/{site}/maps/{map_id}/congestion-heatmap")
def congestion_heatmap(site: str, map_id: str, request: Request):
    coord = request.app.state.job_coordinator
    try:
        if not request.app.state.sites.map_store(site).has_map(map_id):
            raise LookupError(f"맵 {map_id} 없음")
    except Exception as exc:
        raise HTTPException(404, str(exc)) from None
    with coord.lock:
        return coord.traffic.congestion_heatmap(site, map_id)


@router.get("/sites/{site}/battery-remaining")
def battery_remaining(site: str, request: Request):
    coord = request.app.state.job_coordinator
    try:
        request.app.state.sites.get_site(site)
    except Exception as exc:
        raise HTTPException(404, str(exc)) from None
    with coord.lock:
        return coord.battery_remaining(site)


@router.get("/sites/{site}/assignment-policy")
def get_assignment_policy(site: str, request: Request):
    return request.app.state.policy_tuner.get(site)


@router.put("/sites/{site}/assignment-policy")
def apply_assignment_policy(site: str, body: AssignmentWeightsIn, request: Request):
    weights = _tuning(lambda: request.app.state.policy_tuner.apply(site, body.model_dump()))
    request.app.state.events.record("ai.assignment_policy", site_id=site, weights=weights)
    return weights


@router.post("/sites/{site}/assignment-policy/tune")
def tune_assignment_policy(site: str, body: TunePolicyIn, request: Request):
    result = _tuning(lambda: request.app.state.policy_tuner.tune(body.samples, body.grid))
    return {"site_id": site, **result}


@router.get("/sites/{site}/anomalies")
def list_anomalies(site: str, request: Request, open: bool = True):
    rows = [
        row for row in request.app.state.alerts.list(site=site, open_only=open)
        if row["rule"] == "anomaly"
    ]
    return {"anomalies": rows, "count": len(rows)}


@router.get("/datasets")
def list_datasets(request: Request):
    return {"datasets": request.app.state.datasets.list()}


@router.get("/datasets/{version}")
def get_dataset(version: str, request: Request):
    try:
        return request.app.state.datasets.get(version)
    except DatasetError as exc:
        raise HTTPException(404, str(exc)) from None
