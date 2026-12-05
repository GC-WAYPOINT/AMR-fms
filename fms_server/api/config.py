"""운영 규칙 REST 라우터 (FR-A-23, 설계서 API-084·085).

    GET /api/v1/sites/{site_id}/config/dispatch     현재 규칙 (없으면 기본값) + updated_at·updated_by
    PUT /api/v1/sites/{site_id}/config/dispatch     바꿀 항목만 (admin). 범위 밖 422, 알 수 없는 항목 422

설계서의 `?site_id=` 대신 다른 현장 API 처럼 경로에 둔다. 값의 의미·반영 범위는 `strategy_config.py`.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from fms_server.appdb import iso
from fms_server.auth import resolve_identity
from fms_server.sites import SiteError, SiteNotFound
from fms_server.strategy_config import StrategyConfigError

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
    request.app.state.events.record("config.dispatch_changed", site_id=site_id,
                                    actor=(identity or {}).get("name"), values=values)
    return _out(result)
