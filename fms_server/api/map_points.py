"""실시간 맵에서 목적지/충전 도킹 스테이션 등록. 화면의 맵 버전을 검사한다."""
import math
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from fms_server.locations import LocationError, LocationNotFound
from fms_server.mapkit.chargers import Charger, approach_name, approach_pose
from fms_server.mapkit.store import MapStoreError, MapVersionConflict, _EDIT_LOCK
from fms_server.sites import SiteError, SiteNotFound

router = APIRouter(prefix='/api/v1/sites/{site_id}/maps/{map_id}', tags=['map points'])


class MapPoseRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, str_strip_whitespace=True)
    base_version: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=128)
    x: float
    y: float
    theta: float = Field(default=0, ge=-math.pi, le=math.pi)


class MapPointRequest(MapPoseRequest):
    type: Literal['station', 'waypoint', 'parking', 'other'] = 'station'


class DockingStationRequest(MapPoseRequest):
    entry: Literal['FORWARD', 'BACKWARD'] = 'FORWARD'


def _create(request, site, map_id, body, *, docking=False):
    registry = request.app.state.sites
    try:
        store = registry.map_store(site)
        locations = registry.location_store(site)
        # 맵 편집과 목적지 쓰기의 락 순서를 통일한다.
        with request.app.state.job_coordinator.lock, _EDIT_LOCK, locations._lock:
            if docking:
                from fms_server.api.traffic import ensure_editable
                ensure_editable(request, site, map_id)
            if store.active_version(map_id) != body.base_version:
                raise MapVersionConflict('맵 버전이 변경되었습니다. 새로고침 후 다시 추가하세요.')
            model = store.load_map_model(map_id, body.base_version)
            if not model.in_bounds(body.x, body.y):
                raise LocationError('맵 범위 안의 위치를 선택하세요.')
            try:
                locations.get(body.name)
            except LocationNotFound:
                pass
            else:
                raise LocationError('같은 이름의 목적지가 이미 있습니다.')
            result = None
            if docking:
                result = store.add_charger(map_id, body.base_version, Charger(
                    id=body.name, x=body.x, y=body.y, theta=body.theta, entry=body.entry))
            loc, warnings = locations.create(body.name, map_id, body.x, body.y, body.theta,
                                             type='charger' if docking else body.type)
            approach = None
            if docking:
                # 도킹 스테이션과 함께 진입 노드를 만든다. 로봇은 이 노드로 move 로 와서 충전기에 밀착한다.
                ax, ay, atheta = approach_pose(body.x, body.y, body.theta, body.entry)
                try:
                    approach, extra = locations.create(approach_name(body.name), map_id, ax, ay, atheta, 'waypoint')
                    warnings = [*warnings, *extra]
                except LocationError as exc:
                    warnings = [*warnings, f'진입 노드를 만들지 못했습니다: {exc}']
            if result:
                try:
                    store.activate(map_id, result.version)
                except Exception:
                    if approach is not None:
                        locations.delete(approach.name)
                    locations.delete(loc.name)
                    raise
        notified = request.app.state.coordinator.notify_map_activated(site, map_id) if result else []
        return {'name': loc.name, 'map_id': map_id, 'type': loc.type,
                'x': loc.x, 'y': loc.y, 'theta': loc.theta,
                'version': result.version if result else body.base_version,
                'approach': approach.name if approach is not None else None,
                'warnings': warnings, 'notified_robots': notified}
    except MapVersionConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except SiteNotFound as exc:
        raise HTTPException(404, str(exc)) from None
    except (LocationError, MapStoreError, SiteError) as exc:
        raise HTTPException(422, str(exc)) from None


@router.post('/locations')
def create_map_location(site_id: str, map_id: str, body: MapPointRequest, request: Request):
    return _create(request, site_id, map_id, body)


@router.post('/docking-stations')
def create_docking_station(site_id: str, map_id: str, body: DockingStationRequest, request: Request):
    return _create(request, site_id, map_id, body, docking=True)


class DockingStationUpdate(BaseModel):
    """도킹 스테이션(충전소) 수정. 이름(=충전기 ID)은 바꾸지 않는다."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    base_version: str = Field(min_length=1)
    x: float
    y: float
    theta: float = Field(default=0, ge=-math.pi, le=math.pi)
    entry: Literal['FORWARD', 'BACKWARD'] | None = None


@router.get('/docking-stations/{name}')
def get_docking_station(site_id: str, map_id: str, name: str, request: Request):
    registry = request.app.state.sites
    try:
        charger = registry.map_store(site_id).charger_entry(map_id, name)
    except SiteNotFound as exc:
        raise HTTPException(404, str(exc)) from None
    except (MapStoreError, SiteError) as exc:
        raise HTTPException(422, str(exc)) from None
    if charger is None:
        raise HTTPException(404, f'도킹 스테이션 {name!r} 이(가) 이 맵에 없습니다.')
    return {'name': charger.id, 'x': charger.x, 'y': charger.y, 'theta': charger.theta, 'entry': charger.entry}


@router.put('/docking-stations/{name}')
def update_docking_station(site_id: str, map_id: str, name: str, body: DockingStationUpdate, request: Request):
    registry = request.app.state.sites
    try:
        store = registry.map_store(site_id)
        locations = registry.location_store(site_id)
        with request.app.state.job_coordinator.lock, _EDIT_LOCK, locations._lock:
            from fms_server.api.traffic import ensure_editable
            ensure_editable(request, site_id, map_id)
            if store.active_version(map_id) != body.base_version:
                raise MapVersionConflict('맵 버전이 변경되었습니다. 새로고침 후 다시 편집하세요.')
            loc = locations.get(name)
            if loc.map_id != map_id or loc.type != 'charger':
                raise LocationError('이 맵의 충전소 목적지가 아닙니다.')
            old = (loc.x, loc.y, loc.theta)
            previous = store.charger_entry(map_id, name)
            result = store.update_charger(map_id, body.base_version, name, x=body.x, y=body.y,
                                          theta=body.theta, entry=body.entry)
            entry = body.entry or (previous.entry if previous else '') or 'FORWARD'
            loc, warnings = locations.update(name, x=body.x, y=body.y, theta=body.theta)
            # 진입 노드도 함께 옮긴다 (없으면 만든다 — 노드 도입 전에 만든 충전소).
            ax, ay, atheta = approach_pose(body.x, body.y, body.theta, entry)
            approach_old = None
            try:
                try:
                    current = locations.get(approach_name(name))
                except LocationNotFound:
                    locations.create(approach_name(name), map_id, ax, ay, atheta, 'waypoint')
                    approach_old = False
                else:
                    approach_old = (current.x, current.y, current.theta)
                    locations.update(approach_name(name), x=ax, y=ay, theta=atheta)
            except LocationError as exc:
                warnings = [*warnings, f'진입 노드를 갱신하지 못했습니다: {exc}']
            try:
                store.activate(map_id, result.version)
            except Exception:
                locations.update(name, x=old[0], y=old[1], theta=old[2])
                if approach_old is False:
                    locations.delete(approach_name(name))
                elif approach_old:
                    locations.update(approach_name(name), x=approach_old[0], y=approach_old[1], theta=approach_old[2])
                raise
        notified = request.app.state.coordinator.notify_map_activated(site_id, map_id)
        return {'name': loc.name, 'map_id': map_id, 'type': loc.type, 'x': loc.x, 'y': loc.y, 'theta': loc.theta,
                'version': result.version, 'warnings': warnings, 'notified_robots': notified}
    except MapVersionConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except (SiteNotFound, LocationNotFound) as exc:
        raise HTTPException(404, str(exc)) from None
    except (LocationError, MapStoreError, SiteError) as exc:
        raise HTTPException(422, str(exc)) from None
