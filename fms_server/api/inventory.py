"""재고 REST 라우터 — 자재·컨테이너 등록과 초기 배치 (FR-A-24, 설계서 API-170~173).

    GET  /api/v1/items?with_stock=&site_id=          자재 목록 (with_stock 이면 상태별 수량)
    POST /api/v1/items                               {item_code, name}            201, 중복 409
    GET  /api/v1/sites/{site_id}/containers          ?page&size&item_code&location_id&robot_id&status&locked
    POST /api/v1/sites/{site_id}/containers          {containers: [{container_id, item_code?, qty, location}]}
                                                     201 {count}. 틀린 행이 있으면 전체 취소, 422 {errors: [{row, container_id, reason}]}

시각(`created_at`·`updated_at`)은 기존 REST 처럼 ISO 8601 UTC 문자열로 응답한다 (DB 는 epoch 초).
자재 코드는 전역, 컨테이너는 현장 데이터라 설계서의 `/containers` 를 현장 경로 아래에 둔다.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictInt

from fms_server.appdb import iso
from fms_server.inventory import ContainerRow, InventoryConflict, InventoryError, InventoryRowsError, InventoryStore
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


def _inventory(request: Request) -> InventoryStore:
    return InventoryStore(request.app.state.db)


def _raise(exc: InventoryError):
    if isinstance(exc, InventoryRowsError):
        raise HTTPException(status_code=422, detail={"message": str(exc), "errors": exc.errors}) from None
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
