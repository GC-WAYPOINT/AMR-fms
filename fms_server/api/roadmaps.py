"""로드맵 초안 생성/명시적 저장. 기존 사이트 범위 URL과 인증 계약을 유지한다."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from fms_server.mapkit.roadmap import generate, validate_geometry
from fms_server.mapkit.store import MapStoreError, MapVersionConflict, _EDIT_LOCK
from fms_server.roadmaps import Roadmap, RoadmapError, RoadmapNotFound, RoadmapStore, components
from fms_server.sites import SiteNotFound

router = APIRouter(prefix='/api/v1/sites/{site_id}/maps/{map_id}/roadmap', tags=['roadmap'])


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    map_version: str = Field(min_length=1)
    max_edge_len: float = Field(default=3.0, gt=0, le=20)
    robot_width: float = Field(default=0.5, gt=0, le=5)


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    map_version: str = Field(min_length=1)
    start: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    speed: float = Field(default=1.0, gt=0, le=10)
    robot_width: float = Field(default=0.5, gt=0, le=5)
    edge_delays: dict[str, float] = Field(default_factory=dict)


class RoutingRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    map_version: str = Field(min_length=1)
    use_for_jobs: bool


def _context(request, site_id, map_id, version=None):
    registry = request.app.state.sites
    store = registry.map_store(site_id)
    active = store.active_version(map_id)
    if not active:
        raise RoadmapNotFound('활성 맵 버전이 없습니다.')
    if version is not None and active != version:
        raise MapVersionConflict('활성 맵 버전이 바뀌었습니다. 다시 생성하세요.')
    return store, active


def _storage(request):
    # 설정을 테스트에서 교체해도 그 시점의 데이터 루트를 사용한다.
    root = request.app.state.sites._sites_root.parent
    db = getattr(request.app.state, 'db', None)
    return RoadmapStore(root, app_db=db)


def _admin(request):
    if getattr(request.app.state.settings, 'auth', False):
        if request.state.api_key['role'] != 'admin':
            raise HTTPException(403, '로드맵 생성/저장은 admin 권한이 필요합니다.')


def _error(exc):
    if isinstance(exc, MapVersionConflict):
        return HTTPException(409, str(exc))
    if isinstance(exc, (SiteNotFound, RoadmapNotFound)):
        return HTTPException(404, str(exc))
    return HTTPException(422, str(exc))


@router.post('/generate', response_model=Roadmap)
def generate_roadmap(site_id: str, map_id: str, body: GenerateRequest, request: Request):
    _admin(request)
    try:
        # 느린 골격화는 coordinator 락을 잡지 않는다. 명시적 버전으로 읽고 반환 전에 재검사한다.
        store, version = _context(request, site_id, map_id, body.map_version)
        locations = [loc for loc in request.app.state.sites.location_store(site_id).list() if loc.map_id == map_id]
        graph = generate(store.load_map_model(map_id, version), map_id, version, locations,
                         robot_width=body.robot_width, max_edge_len=body.max_edge_len)
        _context(request, site_id, map_id, version)
        return graph
    except (SiteNotFound, MapStoreError, RoadmapError) as exc:
        raise _error(exc) from None


@router.get('', response_model=Roadmap)
def get_roadmap(site_id: str, map_id: str, request: Request):
    try:
        _, version = _context(request, site_id, map_id)
        return _storage(request).load(map_id, version)
    except (SiteNotFound, MapStoreError, RoadmapError) as exc:
        raise _error(exc) from None


@router.put('')
def save_roadmap(site_id: str, map_id: str, body: Roadmap, request: Request):
    """FR-A-08의 저장 API. FR-A-07 생성 초안과 분리한다."""
    _admin(request)
    try:
        if body.map_id != map_id:
            raise RoadmapError('경로의 map_id와 그래프 map_id가 다릅니다.')
        store, version = _context(request, site_id, map_id, body.map_version)
        model = store.load_map_model(map_id, version)
        # 버전별 맵 파일은 불변이다. 느린 기하 검사는 락 밖에서 하고 교체 전에 버전을 재검사한다.
        validate_geometry(body, model)
        with request.app.state.job_coordinator.lock, _EDIT_LOCK:
            _context(request, site_id, map_id, body.map_version)
            # 진행 중 작업은 변경 전 그래프로 끝낸다. 현재는 안전하게 편집 자체를 차단한다.
            from fms_server.api.traffic import ensure_editable
            ensure_editable(request, site_id, map_id)
            if (not body.use_for_jobs and request.app.state.job_coordinator.traffic.options(site_id,map_id)['traffic_control']
                    == 'RESERVATION'):
                raise HTTPException(409, 'ZONE 전략으로 전환한 뒤 로드맵 작업 적용을 끄세요.')
            locations = [loc for loc in request.app.state.sites.location_store(site_id).list() if loc.map_id == map_id]
            positions = {n.node_id: model.world_to_pixel(n.x, n.y) for n in body.nodes}
            for loc in locations:
                mapped = body.locations.get(loc.name)
                if mapped not in positions or positions[mapped] != model.world_to_pixel(loc.x, loc.y):
                    raise RoadmapError(f'목적지 매핑이 누락되었거나 위치가 바뀌었습니다: {loc.name}')
            if set(body.locations) - {loc.name for loc in locations}:
                raise RoadmapError('삭제되거나 다른 맵의 목적지가 그래프에 남아 있습니다.')
            _storage(request).save(body)
        return {'nodes': len(body.nodes), 'edges': len(body.edges),
                'components': len(components(body)), 'warnings': body.warnings}
    except (SiteNotFound, MapStoreError, RoadmapError) as exc:
        raise _error(exc) from None


@router.post('/validate')
def validate_roadmap(site_id: str, map_id: str, body: Roadmap, request: Request):
    """저장 없이 연결성과 주행 영역을 검사한다. 권한·버전 검사는 저장과 같다."""
    _admin(request)
    try:
        store, version = _context(request, site_id, map_id, body.map_version)
        errors = []
        model = store.load_map_model(map_id, version)
        if body.map_id != map_id:
            errors.append('경로의 map_id와 그래프 map_id가 다릅니다.')
        try:
            validate_geometry(body, model)
        except RoadmapError as exc:
            errors.append(str(exc))
        positions = {n.node_id:model.world_to_pixel(n.x,n.y) for n in body.nodes}
        locations = [l for l in request.app.state.sites.location_store(site_id).list() if l.map_id==map_id]
        for loc in locations:
            if positions.get(body.locations.get(loc.name)) != model.world_to_pixel(loc.x,loc.y):
                errors.append(f'목적지 연결을 확인하세요: {loc.name}')
        if set(body.locations)-{l.name for l in locations}:
            errors.append('삭제되거나 다른 맵의 목적지가 그래프에 남아 있습니다.')
        _context(request,site_id,map_id,version)
        return {'valid':not errors,'errors':errors,'components':[sorted(c) for c in components(body)]}
    except (SiteNotFound, MapStoreError, RoadmapError) as exc:
        raise _error(exc) from None


@router.post('/plan')
def plan_roadmap(site_id: str, map_id: str, body: PlanRequest, request: Request):
    """경로 계산만 수행한다. 예약 확보나 MQTT 명령 발행은 하지 않는다."""
    from fms_server.planner import Planner
    try:
        _context(request, site_id, map_id, body.map_version)
        planner = Planner(_storage(request).load(map_id, body.map_version))
        path = planner.plan(map_id, body.start, body.goal, speed=body.speed,
                            robot_width=body.robot_width, edge_delays=body.edge_delays)
        _context(request, site_id, map_id, body.map_version)
        return {'map_version': body.map_version, 'path': path,
                'positions': [{'node_id': n, 'x': planner.nodes[n].x, 'y': planner.nodes[n].y} for n in path],
                'reserved': False}
    except (SiteNotFound, MapStoreError, RoadmapError) as exc:
        raise _error(exc) from None


@router.put('/routing')
def set_job_routing(site_id: str, map_id: str, body: RoutingRequest, request: Request):
    _admin(request)
    try:
        with request.app.state.job_coordinator.lock, _EDIT_LOCK:
            _context(request, site_id, map_id, body.map_version)
            from fms_server.api.traffic import ensure_editable
            ensure_editable(request, site_id, map_id)
            if (not body.use_for_jobs and request.app.state.job_coordinator.traffic.options(site_id,map_id)['traffic_control']
                    == 'RESERVATION'):
                raise HTTPException(409, 'ZONE 전략으로 전환한 뒤 로드맵 작업 적용을 끄세요.')
            # 점유 존이 없는 기존 작업도 실행 중에는 경로 전략을 바꾸지 않는다.
            for job in request.app.state.jobs.list(site_id):
                if job.status.value not in ('assigned', 'working', 'canceling'):
                    continue
                assignment = request.app.state.sites.assignment_for(job.robot_id) if job.robot_id else None
                if assignment and assignment.map_id == map_id:
                    raise HTTPException(409, '작업이 진행 중입니다. 종료 후 경로 방식을 바꾸세요.')
            db = _storage(request)
            graph = db.load(map_id, body.map_version)
            graph.use_for_jobs = body.use_for_jobs
            db.save(graph)
            return {'use_for_jobs': graph.use_for_jobs, 'map_version': graph.map_version}
    except (SiteNotFound, MapStoreError, RoadmapError) as exc:
        raise _error(exc) from None
