"""재고 REST 라우터 — 자재·컨테이너 등록과 초기 배치 (FR-A-24, 설계서 API-170~173).

    GET  /api/v1/items?with_stock=&site_id=          자재 목록 (with_stock 이면 상태별 수량)
    POST /api/v1/items                               {item_code, name}            201, 중복 409
    GET  /api/v1/sites/{site_id}/containers          ?page&size&item_code&location_id&robot_id&status&locked
    POST /api/v1/sites/{site_id}/containers          {containers: [{container_id, item_code?, qty, location}]}
                                                     201 {count}. 틀린 행이 있으면 전체 취소, 422 {errors: [{row, container_id, reason}]}
    PATCH /api/v1/sites/{site_id}/containers/{id}    {location?, status?, reason} 보정 (FR-A-25, API-174, admin)
                                                     잠김·이동 중 409(ERR-4014), 대상 자리 점유 409(ERR-4015)
    GET  /api/v1/sites/{site_id}/inventory/logs      ?page&size&container_id&event&from&to 이력 (API-176, admin)

시각(`created_at`·`updated_at`)은 기존 REST 처럼 ISO 8601 UTC 문자열로 응답한다 (DB 는 epoch 초).
자재 코드는 전역, 컨테이너는 현장 데이터라 설계서의 `/containers` 를 현장 경로 아래에 둔다.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, StrictInt

from fms_server.appdb import iso
from datetime import datetime, timezone

from fms_server.auth import resolve_identity
from fms_server.inventory import (PLACE_TYPES, ContainerRow, InventoryConflict, InventoryError, InventoryNotFound,
                                  InventoryRowsError, InventoryStore)
from fms_server.sites import SiteError, SiteNotFound

router = APIRouter(prefix="/api/v1", tags=["inventory"])


class CreateItemRequest(BaseModel):
    item_code: str
    name: str


class ContainerIn(BaseModel):
    container_id: str
    item_code: Optional[str] = None
    qty: StrictInt = 0   # true·"3" 같은 값을 정수로 바꿔 받지 않는다
    location: str


class RegisterContainersRequest(BaseModel):
    containers: list[ContainerIn]


class AdjustContainerRequest(BaseModel):
    location: Optional[str] = None
    status: Optional[str] = None
    reason: str


def _inventory(request: Request) -> InventoryStore:
    return InventoryStore(request.app.state.db)


def _raise(exc: InventoryError):
    if isinstance(exc, InventoryRowsError):
        raise HTTPException(status_code=422, detail={"message": str(exc), "errors": exc.errors}) from None
    if isinstance(exc, InventoryNotFound):
        raise HTTPException(status_code=404, detail=str(exc)) from None
    if isinstance(exc, InventoryConflict):
        raise HTTPException(status_code=409, detail=str(exc)) from None
    raise HTTPException(status_code=422, detail=str(exc)) from None


def _out(row: dict) -> dict:
    """DB 의 epoch 시각을 기존 REST 규약대로 ISO 8601 UTC 문자열로 바꾼다."""
    for key in ("created_at", "updated_at"):
        if key in row:
            row[key] = iso(row[key])
    return row


def _location_types(request: Request, site_id: str) -> dict[str, str]:
    try:
        store = request.app.state.sites.location_store(site_id)
    except SiteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except SiteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {loc.name: loc.type for loc in store.list()}


@router.get("/items")
def list_items(request: Request, with_stock: bool = False, site_id: Optional[str] = None):
    if site_id is not None:
        _location_types(request, site_id)   # 없는 현장이면 404 (수량 0 으로 오해하지 않게)
    items = _inventory(request).list_items(with_stock=with_stock, site_id=site_id)
    return {"items": [_out(i) for i in items]}


@router.post("/items", status_code=201)
def create_item(request: Request, body: CreateItemRequest):
    try:
        return _out(_inventory(request).create_item(body.item_code, body.name))
    except InventoryError as exc:
        _raise(exc)


@router.get("/sites/{site_id}/containers")
def list_containers(request: Request, site_id: str, page: int = 1, size: int = 20,
                    item_code: Optional[str] = None, location_id: Optional[str] = None,
                    robot_id: Optional[str] = None, status: Optional[str] = None,
                    locked: Optional[bool] = None):
    _location_types(request, site_id)   # 없는 현장이면 404
    try:
        page_ = _inventory(request).list_containers(
            site_id, page=page, size=size, item_code=item_code, location_id=location_id,
            robot_id=robot_id, status=status, locked=locked)
    except InventoryError as exc:
        _raise(exc)
    page_["items"] = [_out(r) for r in page_["items"]]
    return page_


@router.post("/sites/{site_id}/containers", status_code=201)
def register_containers(request: Request, site_id: str, body: RegisterContainersRequest):
    # location 은 JSON 저장소 락으로 먼저 읽고, DB 트랜잭션 안에서는 다른 락을 잡지 않는다.
    locations = _location_types(request, site_id)
    rows = [ContainerRow(row=i, container_id=c.container_id, item_code=c.item_code, qty=c.qty, location=c.location)
            for i, c in enumerate(body.containers, start=1)]
    try:
        count = _inventory(request).register_containers(site_id, rows, locations)
    except InventoryError as exc:
        _raise(exc)
    return {"count": count}


def _require_admin(request: Request) -> Optional[dict]:
    """설계서 권한 ADMIN. 인증이 꺼져 있으면 (기본) 통과한다."""
    if not getattr(request.app.state.settings, "auth", False):
        return None
    identity = resolve_identity(request)   # 인증 dependency 가 이미 확인한 키·계정
    if identity is None or identity.get("role") != "admin":
        raise HTTPException(status_code=403, detail="관리자 권한이 필요하다")
    return identity


def _epoch(value: Optional[datetime]) -> Optional[float]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


@router.patch("/sites/{site_id}/containers/{container_id}")
def adjust_container(request: Request, site_id: str, container_id: str, body: AdjustContainerRequest):
    identity = _require_admin(request) or {}
    locations = _location_types(request, site_id)
    try:
        result = _inventory(request).adjust(site_id, container_id, location=body.location, status=body.status,
                                            reason=body.reason, user_id=identity.get("user_id"),
                                            location_types=locations)
    except InventoryError as exc:
        _raise(exc)
    events = getattr(request.app.state, "events", None)
    if events is not None:
        events.record("inventory.adjusted", site_id=site_id, actor=identity.get("name"), container_id=container_id,
                      log_id=result["log_id"], reason=body.reason, **{"from": result["from"], "to": result["to"]})
    return result


@router.get("/sites/{site_id}/inventory/logs")
def list_inventory_logs(request: Request, site_id: str, page: int = 1, size: int = 20,
                        container_id: Optional[str] = None, event: Optional[str] = None,
                        from_: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None):
    _require_admin(request)
    _location_types(request, site_id)
    try:
        result = _inventory(request).list_logs(site_id, page=page, size=size, container_id=container_id,
                                               event=event, since=_epoch(from_), until=_epoch(to))
    except InventoryError as exc:
        _raise(exc)
    for row in result["items"]:
        row["ts"] = iso(row.pop("created_at"))
        row["from"], row["to"] = row.pop("from_place"), row.pop("to_place")
    return result


@router.get("/sites/{site_id}/inventory/slots")
def list_slots(request: Request, site_id: str, map_id: Optional[str] = None):
    """API-175 슬롯 현황 (FR-U-20): 컨테이너를 두는 자리(보관 슬롯·스테이션·버퍼)마다 놓인 컨테이너와 잠금.
    reserved_job_id 는 그 자리로 가거나 그 자리에서 드는 끝나지 않은 작업 (가장 먼저 만든 것)."""
    try:
        locations = request.app.state.sites.location_store(site_id).list()
    except SiteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except SiteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    slots = [loc for loc in locations
             if loc.type in PLACE_TYPES and (map_id is None or loc.map_id == map_id)]
    jobs: dict[str, str] = {}
    for job in sorted(request.app.state.jobs.list(site_id), key=lambda j: (j.created_at, j.job_id)):
        if job.status.terminal:
            continue
        for command in job.commands:
            if command.kind in ("pickup", "drop") and command.target:
                jobs.setdefault(command.target, job.job_id)
    db = request.app.state.db
    held = {r[0]: dict(r) for r in db.query(
        "SELECT c.location_id, c.container_id, i.item_code, c.qty, c.status, c.reserved_mission_id"
        " FROM container c LEFT JOIN item i ON i.item_id = c.item_id"
        " WHERE c.site_id = ? AND c.location_id IS NOT NULL", (site_id,))}
    locks = {r[0]: r[1] for r in db.query("SELECT location_id, mission_id FROM slot_lock WHERE site_id = ?", (site_id,))}
    items = []
    for loc in sorted(slots, key=lambda l: (l.type, l.name)):
        c = held.get(loc.name) or {}
        items.append({"name": loc.name, "role": loc.type, "map_id": loc.map_id,
                      "container_id": c.get("container_id"), "item_code": c.get("item_code"),
                      "qty": c.get("qty"), "status": c.get("status"),
                      "reserved_mission_id": c.get("reserved_mission_id") or locks.get(loc.name),
                      "reserved_job_id": jobs.get(loc.name)})
    return {"items": items}
