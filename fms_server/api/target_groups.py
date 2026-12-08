"""목적지 묶음 (FR-S-15 오더 분산, fms_server/target_groups.py).

    GET /api/v1/sites/{site_id}/target-groups   {"groups": {"하차A": ["하차칸 1", ...]}}
    PUT /api/v1/sites/{site_id}/target-groups   같은 모양으로 통째로 바꾼다

작업 명령 target 에 "group:<이름>" 을 쓰면 배정 때 묶음 안 칸을 고른다 (docs/traffic.md "목적지 묶음").
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from fms_server.api.events import record
from fms_server.api.jobs import _check_site
from fms_server.target_groups import TargetGroupError

router = APIRouter(prefix="/api/v1/sites/{site_id}/target-groups", tags=["target-groups"])


@router.get("")
def get_groups(site_id: str, request: Request):
    _check_site(request, site_id)
    return {"groups": request.app.state.jobs.target_groups.groups(site_id)}


@router.put("")
def put_groups(site_id: str, body: dict, request: Request):
    _check_site(request, site_id)
    try:
        groups = request.app.state.jobs.target_groups.set_groups(
            site_id, body.get("groups"), request.app.state.sites.location_store(site_id))
    except TargetGroupError as exc:
        raise HTTPException(422, str(exc)) from None
    record(request, "target_groups.updated", site_id=site_id, groups={k: len(v) for k, v in groups.items()})
    return {"groups": groups}
