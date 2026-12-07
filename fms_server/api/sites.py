"""Site / Map / Robot 등록 REST 라우터.

Site (물리 시설) 아래에 맵(물리 구역별)과 로봇이 귀속된다. 맵 관리 규약은
`../CLAUDE.md` "맵 관리 규약" 참고.

    # Site
    POST   /api/v1/sites                                   {site_id, name}
    GET    /api/v1/sites
    GET    /api/v1/sites/{site_id}
    DELETE /api/v1/sites/{site_id}[?force=true]

    # Map (site 에 귀속)
    POST   /api/v1/sites/{site_id}/maps                    파일 묶음 또는 zip 업로드. map_id(UUID) 없으면 새 맵,
                                                           있으면 그 맵의 새 버전
    GET    /api/v1/sites/{site_id}/maps
    GET    /api/v1/sites/{site_id}/maps/{map_id}
    GET    /api/v1/sites/{site_id}/maps/{map_id}/manifest
    GET    /api/v1/sites/{site_id}/maps/{map_id}/bundle    구운 번들 zip (로봇이 받음)
    GET    /api/v1/sites/{site_id}/maps/{map_id}/files/{f}
    GET    /api/v1/sites/{site_id}/maps/{map_id}/export    재업로드용 전체 zip
    POST   /api/v1/sites/{site_id}/maps/{map_id}/activate  {version, notify}

    # Robot (site 에 등록 + 맵 배정)
    POST   /api/v1/sites/{site_id}/robots                  {robot_id, map_id}
    GET    /api/v1/sites/{site_id}/robots
    PUT    /api/v1/sites/{site_id}/robots/{robot_id}       {map_id}  재배정
    DELETE /api/v1/sites/{site_id}/robots/{robot_id}
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from fms_server.locations import LocationError
from fms_server.mapkit.store import (
    LOCATIONS_EXPORT_NAME, MAP_INFO_NAME, MapNameConflict, MapStoreError, _EDIT_LOCK, expand_zip, new_map_id,
)
from fms_server.sites import SiteError, SiteNotFound

log = logging.getLogger("fms.api.sites")

router = APIRouter(prefix="/api/v1/sites", tags=["sites"])


# =============================================================================
# 응답 / 요청 모델
# =============================================================================

class CreateSiteRequest(BaseModel):
    site_id: str
    name: str = ""


class VersionInfoOut(BaseModel):
    version: str
    created_at: str
    is_active: bool


class MapSummaryOut(BaseModel):
    map_id: str
    map_uid: str
    name: str
    active_version: str | None
    versions: list[VersionInfoOut]


class RobotAssignmentOut(BaseModel):
    robot_id: str
    site_id: str
    map_id: str
    registered_at: str
    in_service: bool = True
    note: str = ""
    groups: list[str] = []


class SiteOut(BaseModel):
    site_id: str
    name: str
    created_at: str
    maps: list[MapSummaryOut]
    robots: list[RobotAssignmentOut]
    ops: dict = {}


class SiteBriefOut(BaseModel):
    site_id: str
    name: str
    created_at: str
    map_count: int
    robot_count: int


class IngestResultOut(BaseModel):
    site_id: str
    map_id: str
    map_uid: str
    name: str
    version: str
    created: bool
    activated: bool
    notified_robots: list[str]
    warnings: list[str]
    stats: dict
    requires_confirmation: bool = False
    activation_base_version: str | None = None


class ActivateRequest(BaseModel):
    version: str
    notify: bool = True
    force: bool = False
    base_version: str | None = None


class ActivateResultOut(BaseModel):
    site_id: str
    map_id: str
    version: str
    notified_robots: list[str]
    warnings: list[str] = []


class DeleteMapRequest(BaseModel):
    name: str
    preview_token: str


class RegisterRobotRequest(BaseModel):
    robot_id: str
    map_id: str
    from_site_id: str | None = None


class ReassignRobotRequest(BaseModel):
    map_id: str | None = None           # 없으면 맵 배정은 그대로
    in_service: bool | None = None      # False = 점검(서비스 제외)
    note: str | None = None
    groups: list[str] | None = None


class RegisterRobotResultOut(BaseModel):
    assignment: RobotAssignmentOut
    set_map_sent: bool


# =============================================================================
# 헬퍼
# =============================================================================

def _registry(request: Request):
    return request.app.state.sites


def _coordinator(request: Request):
    return request.app.state.coordinator


def _download_name(filename: str) -> str:
    """헤더는 ASCII로 보내고 실제 파일명은 UTF-8 확장 매개변수에 담는다."""
    fallback = re.sub(r'[^A-Za-z0-9._-]', '_', filename)
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(filename, safe="")}'


def _map_summary_out(summary) -> MapSummaryOut:
    return MapSummaryOut(
        map_id=summary.map_id,
        map_uid=summary.map_uid,
        name=summary.name,
        active_version=summary.active_version,
        versions=[
            VersionInfoOut(version=v.version, created_at=v.created_at, is_active=v.is_active)
            for v in summary.versions
        ],
    )


def _assignment_out(a) -> RobotAssignmentOut:
    return RobotAssignmentOut(
        robot_id=a.robot_id, site_id=a.site_id, map_id=a.map_id, registered_at=a.registered_at,
        in_service=a.in_service, note=a.note, groups=list(a.groups),
    )


def _404(msg: str) -> HTTPException:
    return HTTPException(status_code=404, detail=msg)


def _pop_json(payload: dict[str, bytes], filename: str) -> dict:
    """업로드 묶음에서 FMS 메타 파일을 빼서 읽는다 (맵 원본에는 넣지 않는다)."""
    data = payload.pop(filename, None)
    if data is None:
        return {}
    try:
        value = json.loads(data)
    except ValueError as exc:
        raise MapStoreError(f"{filename} 파싱 실패: {exc}") from None
    if not isinstance(value, dict):
        raise MapStoreError(f"{filename}: JSON 객체여야 한다")
    return value


def _restore_locations(locations, map_id: str, saved: dict) -> list[str]:
    """export 에 담긴 목적지를 새 맵에 다시 등록한다. 못 넣은 것은 경고로 남긴다."""
    warnings: list[str] = []
    for loc_name, entry in saved.items():
        try:
            locations.create(loc_name, map_id, entry["x"], entry["y"], entry.get("theta", 0.0),
                             entry.get("type", "waypoint"), zone_id=entry.get("zone_id"))
            if entry.get("groups"):
                locations.update(loc_name, groups=entry["groups"])
        except (LocationError, KeyError, TypeError, ValueError, AttributeError) as exc:
            warnings.append(f"목적지 {loc_name!r} 복원 안 함: {exc}")
    return warnings


# =============================================================================
# Site
# =============================================================================

@router.post("", response_model=SiteBriefOut)
def create_site(body: CreateSiteRequest, request: Request) -> SiteBriefOut:
    try:
        site = _registry(request).create_site(body.site_id, body.name)
    except SiteError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return SiteBriefOut(
        site_id=site.site_id, name=site.name, created_at=site.created_at,
        map_count=0, robot_count=0,
    )


@router.get("", response_model=list[SiteBriefOut])
def list_sites(request: Request) -> list[SiteBriefOut]:
    registry = _registry(request)
    out = []
    for site in registry.list_sites():
        try:
            map_count = len(registry.map_store(site.site_id).list_maps())
        except Exception:
            map_count = 0
        out.append(SiteBriefOut(
            site_id=site.site_id, name=site.name, created_at=site.created_at,
            map_count=map_count, robot_count=len(site.robots),
        ))
    return out


@router.get("/{site_id}", response_model=SiteOut)
def get_site(site_id: str, request: Request) -> SiteOut:
    registry = _registry(request)
    try:
        site = registry.get_site(site_id)
        maps = registry.map_store(site_id).list_maps()
    except SiteError as exc:
        raise _404(str(exc)) from None
    return SiteOut(
        site_id=site.site_id,
        name=site.name,
        created_at=site.created_at,
        maps=[_map_summary_out(m) for m in maps],
        robots=[_assignment_out(a) for a in site.robots.values()],
        ops=site.ops,
    )


@router.delete("/{site_id}")
def delete_site(site_id: str, request: Request, force: bool = False):
    try:
        with request.app.state.job_coordinator.lock:
            from fms_server.api.traffic import ensure_editable
            for m in _registry(request).map_store(site_id).list_maps():
                ensure_editable(request, site_id, m.map_id)
            _registry(request).delete_site(site_id, force=force)
    except SiteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except SiteError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"deleted": site_id}


# =============================================================================
# Map
# =============================================================================

@router.post("/{site_id}/maps", response_model=IngestResultOut)
async def upload_map(
    site_id: str,
    request: Request,
    map_id: str | None = Form(None, description="기존 맵의 UUID (새 버전). 비우면 새 맵"),
    name: str | None = Form(None, description="맵 표시 이름 (site 안에서 유일)"),
    despeckle_iterations: int | None = Form(None),
    activate: bool = Form(False),
    force: bool = Form(False),
    files: list[UploadFile] = None,  # noqa: RUF013
) -> IngestResultOut:
    registry = _registry(request)
    try:
        store = registry.map_store(site_id)
    except SiteError as exc:
        raise _404(str(exc)) from None
    if not files:
        raise HTTPException(status_code=422, detail="파일이 없다 (맵 메타데이터와 참조 이미지를 올려라)")

    payload: dict[str, bytes] = {}
    for f in files:
        if f.filename:
            payload[f.filename] = await f.read()

    try:
        with request.app.state.job_coordinator.lock, _EDIT_LOCK:
            if len(payload) == 1 and next(iter(payload)).lower().endswith(".zip"):
                payload = expand_zip(next(iter(payload.values())))
            info = _pop_json(payload, MAP_INFO_NAME)
            saved = _pop_json(payload, LOCATIONS_EXPORT_NAME).get("locations") or {}
            map_id = (map_id or "").strip() or None
            name = (name or "").strip() or None
            is_new = map_id is None
            if is_new:
                map_id = new_map_id()
            else:
                try:
                    store.get_map(map_id)
                except MapStoreError as exc:
                    raise _404(str(exc)) from None
            if despeckle_iterations is None:
                despeckle_iterations = int(info.get("despeckle_iterations") or 0)
            if activate:
                from fms_server.api.traffic import ensure_editable
                ensure_editable(request, site_id, map_id)
            previous_version = store.active_version(map_id)
            result = store.ingest_upload(
                map_id, payload, name=name, default_name=str(info.get("name") or "") or None,
                despeckle_iterations=despeckle_iterations, activate=False,
            )
            warnings = list(result.warnings)
            if is_new and saved:
                warnings += _restore_locations(registry.location_store(site_id), map_id, saved)
            from fms_server.map_activation import activation_warnings
            # #2는 기존 맵의 버전 전환을 확인한다. 새 맵 import의 기존 자동 활성화는 유지한다.
            review = activation_warnings(registry,site_id,map_id,result.version) if not is_new else []
            warnings += review
            requires_confirmation = bool(activate and review and not force)
            activated = bool(activate and not requires_confirmation)
            if activated:
                store.activate(map_id,result.version)
    except MapNameConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (MapStoreError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    notified: list[str] = []
    if activated:
        notified = _coordinator(request).notify_map_activated(site_id, map_id)

    return IngestResultOut(
        site_id=site_id, map_id=result.map_id, map_uid=result.map_uid, name=result.name,
        version=result.version, created=result.created, activated=activated,
        notified_robots=notified, warnings=warnings, stats=result.stats,
        requires_confirmation=requires_confirmation, activation_base_version=previous_version,
    )


@router.get("/{site_id}/maps", response_model=list[MapSummaryOut])
def list_maps(site_id: str, request: Request) -> list[MapSummaryOut]:
    try:
        store = _registry(request).map_store(site_id)
    except SiteError as exc:
        raise _404(str(exc)) from None
    return [_map_summary_out(m) for m in store.list_maps()]


@router.get("/{site_id}/maps/{map_id}", response_model=MapSummaryOut)
def get_map(site_id: str, map_id: str, request: Request) -> MapSummaryOut:
    try:
        store = _registry(request).map_store(site_id)
        return _map_summary_out(store.get_map(map_id))
    except (SiteError, MapStoreError) as exc:
        raise _404(str(exc)) from None


@router.get("/{site_id}/maps/{map_id}/manifest")
def get_manifest(site_id: str, map_id: str, request: Request, version: str | None = None):
    try:
        store = _registry(request).map_store(site_id)
        return JSONResponse(store.manifest(map_id, version))
    except (SiteError, MapStoreError) as exc:
        raise _404(str(exc)) from None


@router.get("/{site_id}/maps/{map_id}/bundle")
def get_bundle(site_id: str, map_id: str, request: Request, version: str | None = None):
    try:
        store = _registry(request).map_store(site_id)
        resolved = store.resolve_version(map_id, version)
        data = store.bundle_zip(map_id, resolved)
    except (SiteError, MapStoreError) as exc:
        raise _404(str(exc)) from None
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": _download_name(f'{site_id}-{map_id}-{resolved}.zip'),
            "X-Map-Version": resolved,
        },
    )


@router.get("/{site_id}/maps/{map_id}/export")
def export_map(site_id: str, map_id: str, request: Request, version: str | None = None):
    """재업로드할 수 있는 전체 zip (원본 + 목적지 + 로봇 번들)."""
    registry = _registry(request)
    try:
        store = registry.map_store(site_id)
        with request.app.state.job_coordinator.lock:
            resolved = store.resolve_version(map_id, version)
            locations = {}
            for loc in registry.location_store(site_id).list():
                if loc.map_id == map_id:
                    entry = loc.to_dict()
                    del entry["map_id"]
                    locations[loc.name] = entry
            data = store.export_zip(map_id, resolved, locations)
            filename = quote(f"{store.map_name(map_id)}-{resolved}.zip", safe="")
    except (SiteError, MapStoreError) as exc:
        raise _404(str(exc)) from None
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition":
                f"attachment; filename=\"map-{resolved}.zip\"; filename*=UTF-8''{filename}",
            "X-Map-Version": resolved,
        },
    )


@router.get("/{site_id}/maps/{map_id}/files/{filename}")
def get_file(site_id: str, map_id: str, filename: str, request: Request, version: str | None = None):
    try:
        store = _registry(request).map_store(site_id)
        path = store.file_path(map_id, filename, version)
    except (SiteError, MapStoreError) as exc:
        raise _404(str(exc)) from None
    return FileResponse(path)


@router.post("/{site_id}/maps/{map_id}/activate", response_model=ActivateResultOut)
def activate_map(site_id: str, map_id: str, body: ActivateRequest, request: Request) -> ActivateResultOut:
    try:
        store = _registry(request).map_store(site_id)
        with request.app.state.job_coordinator.lock, _EDIT_LOCK:
            from fms_server.api.traffic import ensure_editable
            ensure_editable(request, site_id, map_id)
            if 'base_version' in body.model_fields_set and store.active_version(map_id)!=body.base_version:
                raise HTTPException(409,'확인 후 활성 버전이 변경되었습니다. 새로고침 후 다시 확인하세요.')
            from fms_server.map_activation import activation_warnings
            warnings=activation_warnings(_registry(request),site_id,map_id,body.version)
            if warnings and not body.force:
                raise HTTPException(409,{'message':'목적지 좌표 경고를 확인한 뒤 활성화하세요.',
                    'requires_confirmation':True,'warnings':warnings,'version':body.version,
                    'base_version':store.active_version(map_id)})
            store.activate(map_id, body.version)
    except (SiteError, MapStoreError) as exc:
        raise _404(str(exc)) from None

    notified: list[str] = []
    if body.notify:
        notified = _coordinator(request).notify_map_activated(site_id, map_id)
    from fms_server.api.events import record
    record(request, "map.activated", site_id=site_id, map_id=map_id, version=body.version)
    return ActivateResultOut(
        site_id=site_id, map_id=map_id, version=body.version, notified_robots=notified, warnings=warnings
    )


# =============================================================================
# Robot
# =============================================================================


@router.get('/{site_id}/maps/{map_id}/delete-preview')
def preview_map_delete(site_id: str, map_id: str, request: Request):
    from fms_server.map_deletion import preview
    try:
        with request.app.state.job_coordinator.lock, _EDIT_LOCK:
            return preview(request.app.state,site_id,map_id)
    except (SiteError,MapStoreError) as exc:
        raise _404(str(exc)) from None


@router.delete('/{site_id}/maps/{map_id}')
def delete_map(site_id: str, map_id: str, body: DeleteMapRequest, request: Request):
    from fms_server.api.events import actor_of,record
    from fms_server.map_deletion import MapDeleteConflict,delete
    if getattr(request.app.state.settings,'auth',False):
        identity=getattr(request.state,'api_key',None)
        if not identity or identity.get('role')!='admin':
            raise HTTPException(403,'맵 삭제는 admin 권한이 필요합니다.')
    try:
        with request.app.state.job_coordinator.lock:
            result=delete(request.app.state,site_id,map_id,body.name,body.preview_token,actor_of(request))
    except MapDeleteConflict as exc:
        raise HTTPException(409,exc.detail) from None
    except (SiteError,MapStoreError) as exc:
        raise _404(str(exc)) from None
    record(request,'map.deleted',site_id=site_id,map_id=map_id,name=result['name'],
        counts=result['counts'],trash_entry=result['trash_entry'])
    return result

@router.post("/{site_id}/robots", response_model=RegisterRobotResultOut)
def register_robot(site_id: str, body: RegisterRobotRequest, request: Request) -> RegisterRobotResultOut:
    try:
        with request.app.state.job_coordinator.lock:
            from fms_server.api.traffic import ensure_robot_editable
            ensure_robot_editable(request, body.robot_id, site_id, body.map_id)
            assignment = _registry(request).register_robot(
                site_id, body.robot_id, body.map_id, from_site_id=body.from_site_id
            )
    except SiteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except SiteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    sent = _coordinator(request).notify_robot(body.robot_id)
    return RegisterRobotResultOut(assignment=_assignment_out(assignment), set_map_sent=sent)


@router.get("/{site_id}/robots", response_model=list[RobotAssignmentOut])
def list_robots(site_id: str, request: Request) -> list[RobotAssignmentOut]:
    try:
        site = _registry(request).get_site(site_id)
    except SiteError as exc:
        raise _404(str(exc)) from None
    return [_assignment_out(a) for a in site.robots.values()]


@router.put("/{site_id}/robots/{robot_id}", response_model=RegisterRobotResultOut)
def reassign_robot(
    site_id: str, robot_id: str, body: ReassignRobotRequest, request: Request
) -> RegisterRobotResultOut:
    try:
        with request.app.state.job_coordinator.lock:
            from fms_server.api.traffic import ensure_robot_editable
            registry = _registry(request)
            current = registry.get_site(site_id).robots.get(robot_id)
            sent = False
            if body.map_id is not None and (current is None or current.map_id != body.map_id):
                ensure_robot_editable(request, robot_id, site_id, body.map_id)
                registry.register_robot(site_id, robot_id, body.map_id)
                sent = True
            elif current is None:
                raise SiteNotFound(f"로봇 {robot_id} 는 site {site_id} 에 등록돼 있지 않다")
            was_in_service = current.in_service if current else True
            assignment = registry.update_robot(site_id, robot_id, in_service=body.in_service,
                                               note=body.note, groups=body.groups)
    except SiteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except SiteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if sent or body.map_id is not None:
        sent = _coordinator(request).notify_robot(robot_id)
    if assignment.in_service != was_in_service:
        from fms_server.api.events import record
        record(request, "robot.service", site_id=site_id, robot_id=robot_id,
               in_service=assignment.in_service, note=assignment.note)
    return RegisterRobotResultOut(assignment=_assignment_out(assignment), set_map_sent=sent)


@router.delete("/{site_id}/robots/{robot_id}")
def unregister_robot(site_id: str, robot_id: str, request: Request):
    try:
        with request.app.state.job_coordinator.lock:
            from fms_server.api.traffic import ensure_robot_editable
            ensure_robot_editable(request, robot_id)
            _registry(request).unregister_robot(site_id, robot_id)
    except SiteError as exc:
        raise _404(str(exc)) from None
    return {"unregistered": robot_id, "site_id": site_id}
