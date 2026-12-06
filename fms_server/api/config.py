"""정책 REST 라우터: 운영 규칙 (FR-A-23, 설계서 API-084·085), 할당·트래픽 정책 (FR-A-12, API-080·081).

    GET /api/v1/sites/{site_id}/config/dispatch     현재 규칙 (없으면 기본값) + updated_at·updated_by
    PUT /api/v1/sites/{site_id}/config/dispatch     바꿀 항목만 (admin). 범위 밖 422, 알 수 없는 항목 422
    GET /api/v1/sites/{site_id}/config/strategy     할당·트래픽 정책 + updated_at·updated_by + maps(맵별 실제 교통 방식)
    PUT /api/v1/sites/{site_id}/config/strategy     바꿀 항목만 (admin, weights 는 준 키만). 422 범위, 409 실험 실행 중

설계서의 `?site_id=` 대신 다른 현장 API 처럼 경로에 둔다. 값의 의미·반영 범위는 `strategy_config.py`.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from fms_server.appdb import iso
from fms_server.auth import resolve_identity
from fms_server.sites import SiteError, SiteNotFound
from fms_server.strategy_config import StrategyConfigConflict, StrategyConfigError

router = APIRouter(prefix="/api/v1/sites/{site_id}/config", tags=["config"])


def _check_site(request: Request, site_id: str) -> None:
    try:
        request.app.state.sites.get_site(site_id)
    except SiteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except SiteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _out(values: dict) -> dict:
    values = dict(values)
    values.pop("allocator", None)   # 할당 전략은 정책 설정(API-080·081, FR-A-12) 범위
    values["updated_at"] = iso(values["updated_at"]) if values["updated_at"] is not None else None
    return values


@router.get("/dispatch")
def get_dispatch(request: Request, site_id: str):
    _check_site(request, site_id)
    return _out(request.app.state.strategy_config.dispatch(site_id))


@router.put("/dispatch")
def put_dispatch(request: Request, site_id: str, body: dict[str, Any] = Body(...)):
    _check_site(request, site_id)
    settings = request.app.state.settings
    identity = resolve_identity(request) if getattr(settings, "auth", False) else None
    if getattr(settings, "auth", False) and (identity is None or identity.get("role") != "admin"):
        raise HTTPException(status_code=403, detail="관리자 권한이 필요하다")
    values = {k: v for k, v in body.items() if k != "site_id"}   # 설계서 본문의 site_id 는 경로와 같아야 한다
    if "site_id" in body and body["site_id"] != site_id:
        raise HTTPException(status_code=422, detail="본문의 site_id 가 경로와 다르다")
    try:
        result = request.app.state.strategy_config.update_dispatch(site_id, values, (identity or {}).get("user_id"))
    except StrategyConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except StrategyConfigConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    request.app.state.events.record("config.dispatch_changed", site_id=site_id,
                                    actor=(identity or {}).get("name"), values=values)
    return _out(result)


def _admin(request: Request):
    settings = request.app.state.settings
    identity = resolve_identity(request) if getattr(settings, "auth", False) else None
    if getattr(settings, "auth", False) and (identity is None or identity.get("role") != "admin"):
        raise HTTPException(status_code=403, detail="관리자 권한이 필요하다")
    return identity or {}


def _strategy_out(request: Request, site_id: str, values: dict) -> dict:
    values = dict(values)
    values["updated_at"] = iso(values["updated_at"]) if values["updated_at"] is not None else None
    # 맵별 실제 값: 맵 교통 설정 > 현장 정책(위 값) > 기본값 (#37, TrafficController.options)
    maps = {}
    try:
        traffic = request.app.state.job_coordinator.traffic
        for m in request.app.state.sites.map_store(site_id).list_maps():
            options = traffic.options(site_id, m.map_id)
            maps[m.map_id] = {k: options.get(k) for k in ("traffic_control", "lookahead_nodes", "safety_margin_sec")}
    except Exception:
        pass
    values["maps"] = maps
    return values


@router.get("/strategy")
def get_strategy(request: Request, site_id: str):
    _check_site(request, site_id)
    return _strategy_out(request, site_id, request.app.state.strategy_config.strategy(site_id))


@router.put("/strategy")
def put_strategy(request: Request, site_id: str, body: dict[str, Any] = Body(...)):
    _check_site(request, site_id)
    identity = _admin(request)
    if "site_id" in body and body["site_id"] != site_id:
        raise HTTPException(status_code=422, detail="본문의 site_id 가 경로와 다르다")
    values = {k: v for k, v in body.items() if k != "site_id"}
    store = request.app.state.strategy_config
    before = store.strategy(site_id)
    try:
        result = store.update_strategy(site_id, values, identity.get("user_id"))
    except StrategyConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except StrategyConfigConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    keys = set(values) - {"weights"}
    request.app.state.events.record(
        "config.strategy_changed", site_id=site_id, actor=identity.get("name"),
        before={k: before[k] for k in keys} | ({"weights": before["weights"]} if "weights" in values else {}),
        after={k: result[k] for k in keys} | ({"weights": result["weights"]} if "weights" in values else {}))
    return _strategy_out(request, site_id, result)
