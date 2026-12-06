"""실험 시나리오 REST (FR-A-18, API-130~133·139). 권한 ADMIN (auth._ADMIN_PREFIXES).

    GET    /api/v1/experiments/scenarios[?name=]        목록 (name 이 있으면 그 시나리오만)   API-130
    GET    /api/v1/experiments/scenarios/{id}           상세                                  API-130
    POST   /api/v1/experiments/scenarios                {yaml, name?} -> 201                  API-131
    PUT    /api/v1/experiments/scenarios/{id}           {yaml, name?} -> 200                  API-132
    DELETE /api/v1/experiments/scenarios/{id}           -> 204 (실행 기록이 있으면 409)       API-133
    POST   /api/v1/experiments/scenarios/validate       {yaml} -> 200 {valid, summary, ...}   API-139
    POST·GET·PATCH /api/v1/experiments/runs…, POST …/runs/{id}/stop  실험 실행 모니터 (FR-A-19, API-134~137, 아래)

오류: YAML 422 ERR-2008 {code, detail, errors[{line, field, reason}]}, 없음 404 ERR-3008,
이름 중복 409 ERR-3007, 참조 중 삭제 409 ERR-4003. detail 은 MSG-111 형식 "N번째 줄: 원인".
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from fms_server.api.events import record
from fms_server.experiments import (ScenarioConflict, ScenarioError, ScenarioNotFound, ScenarioStore,
                                    run_command, validate_yaml)

router = APIRouter(prefix="/api/v1/experiments", tags=["experiments"])

MAX_YAML = 256 * 1024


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


# -- 실험 실행 모니터 (FR-A-19, API-134~137) ----------------------------------------
#    POST   /api/v1/experiments/runs                    러너 등록 {scenario_id|scenario, seed, host, commits?, run_id?, log_prefix?} -> 201
#    GET    /api/v1/experiments/runs[?status=&limit=]   목록 (최근 시작순, 지표·실시간 값 포함)
#    GET    /api/v1/experiments/runs/{run_id}            상세
#    PATCH  /api/v1/experiments/runs/{run_id}            러너 보고 {progress?, cpu?, status?(DONE|FAILED), metrics?, live?}
#    POST   /api/v1/experiments/runs/{run_id}/stop       중지 요청 (RUNNING -> STOP_REQUESTED)
# 오류: 422 ERR-2009 값, 404 ERR-3009 없음, 409 ERR-4013 상태 충돌.

from fms_server.experiment_runs import RunConflict, RunError, RunNotFound, RunStore  # noqa: E402


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario_id: Optional[int] = None
    scenario: Optional[str] = Field(default=None, max_length=200, description="시나리오 이름 (scenario_id 대신)")
    seed: int = Field(ge=0, le=2**31 - 1)
    host: str = Field(min_length=1, max_length=200)
    commits: Optional[dict] = None
    run_id: Optional[str] = Field(default=None, max_length=128)
    log_prefix: Optional[str] = Field(default=None, max_length=500)


class RunReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    progress: Optional[float] = None
    cpu: Optional[float] = None
    status: Optional[str] = None
    metrics: Optional[dict] = None
    live: Optional[dict] = None


def _runs(request: Request) -> RunStore:
    store = getattr(request.app.state, "experiment_runs", None)
    if store is None or store.db is not request.app.state.db:
        store = request.app.state.experiment_runs = RunStore(request.app.state.db)
    return store


def _run_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, RunNotFound):
        return _error(404, "ERR-3009", str(exc))
    if isinstance(exc, RunConflict):
        return _error(409, "ERR-4013", str(exc))
    return _error(422, "ERR-2009", str(exc))


@router.post("/runs", status_code=201)
def create_run(body: RunCreate, request: Request):
    try:
        run = _runs(request).create(**body.model_dump())
    except (RunError, RunNotFound, RunConflict) as exc:
        return _run_error(exc)
    record(request, "experiment.run_started", run_id=run["run_id"], scenario_id=run["scenario_id"], seed=run["seed"],
           host=run["host"])
    return run


@router.get("/runs")
def list_runs(request: Request, status: Optional[str] = None, limit: int = 100):
    try:
        items = _runs(request).list(status, max(1, min(int(limit), 500)))
    except RunError as exc:
        return _run_error(exc)
    return {"items": items, "count": len(items)}


@router.get("/runs/{run_id}")
def get_run(run_id: str, request: Request):
    try:
        return _runs(request).get(run_id)
    except RunNotFound as exc:
        return _run_error(exc)


@router.patch("/runs/{run_id}")
def report_run(run_id: str, body: RunReport, request: Request):
    try:
        run = _runs(request).report(run_id, **body.model_dump())
    except (RunError, RunNotFound, RunConflict) as exc:
        return _run_error(exc)
    if body.status:
        record(request, "experiment.run_finished", run_id=run_id, status=run["status"], cpu_max=run["cpu_max"])
    return run


@router.post("/runs/{run_id}/stop")
def stop_run(run_id: str, request: Request):
    try:
        run = _runs(request).request_stop(run_id)
    except (RunNotFound, RunConflict) as exc:
        return _run_error(exc)
    record(request, "experiment.run_stop_requested", run_id=run_id)
    return run
