"""맵별 동시 이동 허가 설정과 점유/대기 상태 조회."""
import time
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from fms_server.mapkit.store import MapStoreError
from fms_server.sites import SiteError

router = APIRouter(prefix='/api/v1/sites/{site_id}/maps/{map_id}/traffic', tags=['traffic'])
reservation_router = APIRouter(prefix='/api/v1/traffic', tags=['traffic'])


def ensure_editable(request, site_id, map_id):
    """호출자가 coordinator.lock을 보유한 상태에서 맵 변경과 허가를 직렬화한다."""
    coord = request.app.state.job_coordinator
    key = coord.traffic.key(site_id, map_id)
    if (any(v['map'] == key for v in coord.traffic.data['leases'].values())
            or any(p.site_id == site_id and p.map_id == map_id for p in coord.traffic.reservations.table.plans())
            or any(j.traffic.get('map') == key and not j.status.terminal
                   for j in request.app.state.jobs.list(site_id))):
        raise HTTPException(409, '교통 예약·대기 작업이 있습니다. 모두 종료한 뒤 맵을 변경하세요.')


def ensure_robot_editable(request, robot_id, site_id=None, map_id=None):
    coord = request.app.state.job_coordinator
    assignment = request.app.state.sites.assignment_for(robot_id)
    if assignment and assignment.site_id == site_id and assignment.map_id == map_id:
        return
    if (any(v['robot'] == robot_id for v in coord.traffic.data['leases'].values())
            or any(p.robot_id == robot_id for p in coord.traffic.reservations.table.plans())
            or any(j.robot_id == robot_id and j.traffic and not j.status.terminal
                   for j in request.app.state.jobs.list())):
        raise HTTPException(409, '교통 예약·대기 중인 로봇의 맵 배정·등록을 변경할 수 없습니다.')


class TrafficSettings(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    max_moving_robots: int | None = Field(default=None, ge=1)
    conflict_pause: bool | None = None   # 경로 교차 예고 때 우선순위 낮은 로봇을 잠깐 세운다 (실험, 기본 끔)
    traffic_control: Literal['ZONE', 'RESERVATION'] = 'ZONE'
    safety_margin_sec: float = Field(default=.5, ge=0, le=60)
    lookahead_nodes: int = Field(default=3, ge=1, le=5)
    route_policy: Literal['distance', 'rule', 'ai'] | None = None   # AI 경로 비용 (FR-S-15)
    assign_wait: bool | None = None


def coordinator(request, site_id, map_id):
    try:
        if not request.app.state.sites.map_store(site_id).has_map(map_id):
            raise MapStoreError(f'맵 {map_id} 없음')
    except (SiteError, MapStoreError) as exc:
        raise HTTPException(404, str(exc)) from None
    return request.app.state.job_coordinator


@router.get('')
def get_traffic(site_id: str, map_id: str, request: Request):
    coord = coordinator(request, site_id, map_id)
    with coord.lock:
        return coord.traffic.snapshot(site_id, map_id)


@router.put('')
def set_traffic(site_id: str, map_id: str, body: TrafficSettings, request: Request):
    coord = coordinator(request, site_id, map_id)
    with coord.lock:
        fields = body.model_fields_set
        strategy = fields & {'traffic_control', 'safety_margin_sec', 'lookahead_nodes'}
        if strategy:
            if getattr(request.app.state.settings, 'auth', False) and request.state.api_key['role'] != 'admin':
                raise HTTPException(403, '예약 전략 설정은 admin 권한이 필요합니다.')
            ensure_editable(request, site_id, map_id)
            for job in request.app.state.jobs.list(site_id):
                assignment = request.app.state.sites.assignment_for(job.robot_id) if job.robot_id else None
                if (job.status.value in ('assigned','working','canceling') and assignment and assignment.map_id == map_id):
                    raise HTTPException(409, '진행 중 작업을 종료한 뒤 예약 전략을 바꾸세요.')
            selected = (body.traffic_control if 'traffic_control' in fields
                        else coord.traffic.options(site_id,map_id)['traffic_control'])
            if selected == 'RESERVATION':
                from fms_server.roadmaps import RoadmapStore
                registry = request.app.state.sites
                store = registry.map_store(site_id)
                graph = RoadmapStore(registry._sites_root.parent, app_db=getattr(request.app.state,'db',None))
                if not graph.is_enabled_for_jobs(map_id, store.active_version(map_id)):
                    raise HTTPException(409, '저장된 로드맵의 작업 적용을 먼저 켜세요.')
        if 'max_moving_robots' in fields or not fields:
            # 제한 신설 시 기존 오더의 허가를 취소하지 않는다.
            if any(j.site_id == site_id and not j.status.terminal and j.status.value != 'pending'
                   and not j.traffic for j in request.app.state.jobs.list(site_id)):
                raise HTTPException(409, '기존 작업을 종료한 뒤 이동 제한을 설정하세요.')
            coord.traffic.set_limit(site_id, map_id, body.max_moving_robots)
        if strategy:
            coord.traffic.set_options(site_id, map_id, **{k:getattr(body,k) for k in strategy})
        if body.conflict_pause is not None:
            coord.traffic.set_options(site_id, map_id, conflict_pause=body.conflict_pause)
        extra = {k: getattr(body, k) for k in ('route_policy', 'assign_wait') if getattr(body, k) is not None}
        if extra:   # 정원은 그대로 두고 선택 기능만 바꾼다 (FR-S-15)
            coord.traffic.set_options(site_id, map_id, **extra)
        return coord.traffic.snapshot(site_id, map_id)


@router.get('/reservations')
def get_reservations(site_id: str, map_id: str, request: Request,
                     horizon_s: float = Query(default=30, gt=0, le=3600)):
    coord = coordinator(request, site_id, map_id)
    with coord.lock:
        return {'map_id': map_id, 'site_id': site_id,
                'traffic_control': coord.traffic.options(site_id,map_id)['traffic_control'],
                'items': coord.traffic.reservations.items(site_id,map_id,now=time.time(),horizon_s=horizon_s)}


@reservation_router.get('/reservations')
def get_reservations_by_map(request: Request, map_id: Optional[str] = None, map_uid: Optional[str] = None,
                            horizon_s: float = Query(default=30, gt=0, le=3600)):
    # API-075는 map_id가 전역 UUID임을 전제로 한다. 옛 중복 ID는 현장 범위 API를 사용한다.
    # map_uid: 로봇 State.map_id 값(맵 버전 uid). 뷰어(SIM-16)는 맵 id 를 모르고 이것만 안다.
    if not map_id and not map_uid:
        raise HTTPException(422, 'map_id 또는 map_uid 가 필요합니다.')
    sites = request.app.state.sites
    if map_uid and not map_id:
        for site in sites.list_sites():
            store = sites.map_store(site.site_id)
            for candidate in store.map_ids():
                try:
                    if store.map_uid(candidate) == map_uid:
                        map_id = candidate
                        break
                except Exception:
                    continue
            if map_id:
                break
        if not map_id:
            raise HTTPException(404, '맵을 찾을 수 없습니다.')
    candidates = [site.site_id for site in sites.list_sites()
                  if sites.map_store(site.site_id).has_map(map_id)]
    if not candidates:
        raise HTTPException(404, '맵을 찾을 수 없습니다.')
    if len(candidates) != 1:
        raise HTTPException(409, '동일한 옛 맵 ID가 여러 현장에 있습니다. 현장 범위 API를 사용하세요.')
    return get_reservations(candidates[0],map_id,request,horizon_s)
