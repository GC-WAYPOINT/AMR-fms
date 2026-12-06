"""실험 시나리오 REST (FR-A-18, API-130~133·139). 권한 ADMIN (auth._ADMIN_PREFIXES).

    GET    /api/v1/experiments/scenarios[?name=]        목록 (name 이 있으면 그 시나리오만)   API-130
    GET    /api/v1/experiments/scenarios/{id}           상세                                  API-130
    POST   /api/v1/experiments/scenarios                {yaml, name?} -> 201                  API-131
    PUT    /api/v1/experiments/scenarios/{id}           {yaml, name?} -> 200                  API-132
    DELETE /api/v1/experiments/scenarios/{id}           -> 204 (실행 기록이 있으면 409)       API-133
    POST   /api/v1/experiments/scenarios/validate       {yaml} -> 200 {valid, summary, ...}   API-139

오류: YAML 422 ERR-2008 {code, detail, errors[{line, field, reason}]}, 없음 404 ERR-3008,
이름 중복 409 ERR-3007, 참조 중 삭제 409 ERR-4003. detail 은 MSG-111 형식 "N번째 줄: 원인".
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from fms_server.api.events import record
from fms_server.experiments import (ScenarioConflict, ScenarioError, ScenarioNotFound, ScenarioStore,
                                    run_command, validate_yaml)
from fms_server.run_metrics import RunMetricStore, RunMetricError, RunMetricConflict, RunMetricNotFound

router = APIRouter(prefix="/api/v1/experiments", tags=["experiments"])

MAX_YAML = 256 * 1024


class MetricScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site_id: str = Field(min_length=1)
    robot_ids: list[str] = Field(min_length=1, max_length=50)


def _metrics(request: Request):
    state = request.app.state
    return RunMetricStore(state.db, state.events, state.jobs, state.sites, state.robot_events)


def _metric_call(fn):
    try:
        return fn()
    except RunMetricNotFound as exc:
        raise HTTPException(404, str(exc)) from None
    except RunMetricConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except (RunMetricError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/runs/{run_id}/metrics")
def get_run_metrics(run_id: str, request: Request):
    """저장된 지표만 조회한다. 실행 등록·진행·중지는 FR-A-19 담당 범위다."""
    return _metric_call(lambda: _metrics(request).stored(run_id))


@router.post("/runs/{run_id}/metrics/preview")
def preview_run_metrics(run_id: str, body: MetricScope, request: Request):
    return _metric_call(lambda: _metrics(request).compute(run_id, body.site_id, body.robot_ids))


@router.post("/runs/{run_id}/metrics")
def save_run_metrics(run_id: str, body: MetricScope, request: Request):
    return _metric_call(lambda: _metrics(request).save(run_id, body.site_id, body.robot_ids))


class ScenarioBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    yaml: str = Field(min_length=1, max_length=MAX_YAML, description="FL-05 시나리오 YAML 원문")
    name: Optional[str] = Field(default=None, description="주면 YAML 의 name 과 같아야 한다")


class ValidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    yaml: str = Field(min_length=1, max_length=MAX_YAML)


def _store(request: Request) -> ScenarioStore:
    return ScenarioStore(request.app.state.db)


def _error(status: int, code: str, detail: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"code": code, "detail": detail, **extra})


def _yaml_error(exc: ScenarioError) -> JSONResponse:
    return _error(422, "ERR-2008", str(exc), errors=exc.errors)


def _with_command(request: Request, item: dict) -> dict:
    item["run_command"] = run_command(item["name"], item["seeds"], request.app.state.settings.public_url)
    return item


def _check(request: Request, body: ScenarioBody):
    v = validate_yaml(body.yaml, request.app.state.sites)
    if body.name is not None and body.name != v.name:
        raise ScenarioError([{"line": None, "field": "name",
                              "reason": f"요청의 name '{body.name}' 과 YAML 의 name '{v.name}' 이 다르다"}])
    return v


@router.get("/scenarios")
def list_scenarios(request: Request, name: Optional[str] = None):
    return {"items": [_with_command(request, s) for s in _store(request).list(name)]}


@router.post("/scenarios/validate")
def validate_scenario(body: ValidateBody, request: Request):
    try:
        v = validate_yaml(body.yaml, request.app.state.sites)
    except ScenarioError as exc:
        return _yaml_error(exc)
    return {"valid": True, "summary": v.summary(), "warnings": v.warnings,
            "run_command": run_command(v.name, v.seeds, request.app.state.settings.public_url)}


@router.get("/scenarios/{scenario_id}")
def get_scenario(scenario_id: int, request: Request):
    try:
        return _with_command(request, _store(request).get(scenario_id))
    except ScenarioNotFound as exc:
        return _error(404, "ERR-3008", str(exc))


@router.post("/scenarios", status_code=201)
def create_scenario(body: ScenarioBody, request: Request):
    try:
        v = _check(request, body)
        item = _store(request).create(v, body.yaml)
    except ScenarioError as exc:
        return _yaml_error(exc)
    except ScenarioConflict as exc:
        return _error(409, exc.code, str(exc))
    record(request, "experiment.scenario_saved", site_id=v.site_id, scenario_id=item["scenario_id"],
           name=item["name"], sha256=item["sha256"], created=True)
    return _with_command(request, item)


@router.put("/scenarios/{scenario_id}")
def update_scenario(scenario_id: int, body: ScenarioBody, request: Request):
    store = _store(request)
    try:
        store.get(scenario_id)
        v = _check(request, body)
        item = store.update(scenario_id, v, body.yaml)
    except ScenarioNotFound as exc:
        return _error(404, "ERR-3008", str(exc))
    except ScenarioError as exc:
        return _yaml_error(exc)
    except ScenarioConflict as exc:
        return _error(409, exc.code, str(exc))
    record(request, "experiment.scenario_saved", site_id=v.site_id, scenario_id=scenario_id,
           name=item["name"], sha256=item["sha256"], created=False)
    return _with_command(request, item)


@router.delete("/scenarios/{scenario_id}", status_code=204)
def delete_scenario(scenario_id: int, request: Request):
    try:
        _store(request).delete(scenario_id)
    except ScenarioNotFound as exc:
        return _error(404, "ERR-3008", str(exc))
    except ScenarioConflict as exc:
        return _error(409, exc.code, str(exc))
    record(request, "experiment.scenario_deleted", scenario_id=scenario_id)
    return Response(status_code=204)
