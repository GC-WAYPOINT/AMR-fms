"""맵 픽셀 편집. 항법 원본 이미지에 흰색(주행 가능)/검은색(벽) 사각형을 칠해 새 맵 버전을 굽는다."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from fms_server.mapkit.store import MapStoreError, MapVersionConflict
from fms_server.sites import SiteError

router = APIRouter(prefix='/api/v1/sites/{site_id}/maps/{map_id}/pixels', tags=['map-pixels'])


class PixelRect(BaseModel):
    """이미지 픽셀 좌표 (왼쪽 위 원점). x,y 는 왼쪽 위 칸, width,height 는 칸 수."""
    model_config = ConfigDict(extra='forbid', strict=True)
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    color: Literal['white', 'black']


class PixelEditRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    base_version: str = Field(min_length=1)
    rects: list[PixelRect] = Field(min_length=1, max_length=1000)   # 순서대로 덧칠한다


@router.get('/image')
def source_image(site_id: str, map_id: str, request: Request, version: str | None = None):
    """편집 대상인 원본 항법 이미지 (구역을 굽기 전)."""
    try:
        path = request.app.state.sites.map_store(site_id).source_image_path(map_id, version)
    except (SiteError, MapStoreError) as exc:
        raise HTTPException(404, str(exc)) from None
    return FileResponse(path, headers={'X-Image-Name': path.name})


def _blocked_points(request, store, site_id, map_id, version) -> list[str]:
    """편집 뒤 주행 불가 칸에 놓인 목적지·점유 존 node 이름."""
    model = store.load_map_model(map_id, version)
    annotations = store.load_annotations(map_id, version)
    points = [(loc.name, loc.pose) for loc in annotations.locations]
    points += [(loc.name, loc.pose) for loc in request.app.state.sites.location_store(site_id).list()
               if loc.map_id == map_id]
    for zone in annotations.zones:
        for gate in zone.gates:
            points += [(f'{zone.name} 대기', gate.wait), (f'{zone.name} 출구', gate.exit)]
            points += [(f'{zone.name} 대기열', p) for p in gate.queue]
    return sorted({name for name, p in points if not model.is_free(p.x, p.y)})


@router.post('')
def edit_pixels(site_id: str, map_id: str, body: PixelEditRequest, request: Request):
    coord = request.app.state.job_coordinator
    try:
        with coord.lock:
            from fms_server.api.traffic import ensure_editable
            ensure_editable(request, site_id, map_id)
            store = request.app.state.sites.map_store(site_id)
            uid = store.map_uid(map_id)
            # 달리는 로봇 앞에 벽이 생기지 않게 한다.
            if any(r.state and r.state.map_id == uid and (r.state.order_id or abs(r.state.velocity) > .01)
                   for r in request.app.state.fleet.all()):
                raise HTTPException(409, '이동 중인 로봇이 있습니다. 정지한 뒤 맵을 편집하세요.')
            result = store.edit_pixels(map_id, body.base_version, body.rects)
            blocked = _blocked_points(request, store, site_id, map_id, result.version)
    except MapVersionConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except (SiteError, MapStoreError) as exc:
        raise HTTPException(422, str(exc)) from None
    notified = request.app.state.coordinator.notify_map_activated(site_id, map_id)
    from fms_server.api.events import record
    record(request, 'map.pixels_edited', site_id=site_id, map_id=map_id, version=result.version,
           rects=len(body.rects))
    return {'version': result.version, 'blocked_points': blocked, 'notified_robots': notified}
