"""FMS 서버 진입점 (FastAPI).

    .venv/bin/uvicorn fms_server.main:app --reload

수명 주기:
    시작: SiteRegistry(디스크에서 site 로드) -> Fleet -> MQTT 구독
          -> SiteCoordinator (등록 로봇을 배정 맵과 SET_MAP 동기화)
          -> WebSocket 브로드캐스터
    종료: 역순

브로커(`MQTT_broker`)가 안 떠 있어도 서버는 뜬다. paho 가 재연결을 계속 시도한다
(`FMS_MQTT_REQUIRED=1` 이면 시작 시 연결 실패를 예외로 올린다).
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from fms_server.api.broadcaster import FleetBroadcaster
from fms_server.api.elevators import router as elevators_router
from fms_server.api.jobs import router as jobs_router
from fms_server.api.presets import router as presets_router
from fms_server.presets import PresetStore
from fms_server.allocator import JobAllocator
from fms_server.api.locations import router as locations_router
from fms_server.api.robots import router as robots_router
from fms_server.api.sites import router as sites_router
from fms_server.api.zones import router as zones_router
from fms_server.api.map_pixels import router as map_pixels_router
from fms_server.api.traffic import router as traffic_router, reservation_router
from fms_server.api.roadmaps import router as roadmaps_router
from fms_server.api.map_points import router as map_points_router
from fms_server.api.pickup_stations import router as pickup_stations_router
from fms_server.config import settings
from fms_server.elevator_ctl import ElevatorController
from fms_server.elevator_sim import BuiltinElevatorSim
from fms_server.door_ctl import DoorController
from fms_server.door_sim import BuiltinDoorSim
from fms_server.elevators import ElevatorStore
from fms_server.coordinator import SiteCoordinator
from fms_server.fleet import Fleet
from fms_server.mqtt_client import FmsMqttClient
from fms_server.sites import SiteRegistry
from fms_server.task import JobCoordinator, JobStore, expand_docking_approach
from fms_server.api.events import router as events_router
from fms_server.api.ops import router as ops_router
from fms_server.api.charging import router as charging_router
from fms_server.api.target_groups import router as target_groups_router
from fms_server.target_groups import TargetGroups
from fms_server.api.inventory import router as inventory_router
from fms_server.api.missions import router as missions_router
from fms_server.api.config import router as config_router
from fms_server.api.experiments import router as experiments_router
from fms_server.api.training import router as training_router
from fms_server.api.ai_management import router as ai_management_router
from fms_server.api.observe import EventStream, router as observe_router
from fms_server.api.auth import router as auth_router
from fms_server.api.users import router as users_router
from fms_server.api.copilot import router as copilot_router
from fms_server.copilot import Copilot
from fms_server.alerts import AlertManager
from fms_server.auth import AuthStore, authorize
from fms_server.webhooks import WebhookManager
from fms_server.battery import BatteryManager
from fms_server.scheduler import ScheduleStore, Scheduler
from fms_server.events import EventLog
from fms_server.appdb import AppDb
from fms_server.missions import MissionPlanner
from fms_server.assignment_log import AssignmentLog, recorder as assignment_recorder
from fms_server.strategy_config import StrategyConfig
from fms_server.faults import FaultManager
from fms_server.overlap import OverlapMonitor
from fms_server.robot_events import RobotEventRecorder
from fms_server.training import TrainingRunStore
from fms_server.dataset_catalog import DatasetCatalog
from fms_server.model_registry import ModelRegistry
from fms_server.ai_adapter import AIAdapter
from fms_server.anomaly_monitor import AnomalyMonitor
from fms_server.policy_tuning import PolicyTuner

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("fms.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 새 데이터(사용자·미션·재고 …)용 fms.db. 아래 초기화가 중간에 실패해도 닫히도록 바깥에서 연다.
    appdb = AppDb(settings.data_root)
    try:
        async with _lifespan(app, appdb):
            yield
    finally:
        appdb.close()


@asynccontextmanager
async def _lifespan(app: FastAPI, appdb: AppDb):
    registry = SiteRegistry(settings.data_root)
    events = EventLog(settings.data_root, retention_days=settings.event_retention_days)
    training = TrainingRunStore(appdb, events=events)
    models = ModelRegistry(settings.ai_dir, events=events)
    datasets = DatasetCatalog(settings.ai_dataset_dir)
    ai = AIAdapter(timeout_ms=settings.ai_timeout_ms, breaker_after=settings.ai_breaker_after, events=events)
    try:
        ai.reload(models)
    except Exception:   # 모델 계약 오류가 있어도 FMS 는 규칙값으로 뜬다 (QA D-06)
        log.exception("AI 모델 적재 실패 — 규칙값으로 시작")
    fleet = Fleet(stale_after=settings.robot_stale_after)
    mqtt = FmsMqttClient(fleet, settings)
    coordinator = SiteCoordinator(fleet, registry, mqtt, settings.public_url, robot_token=settings.robot_token)
    auth = AuthStore(settings.data_root)
    if settings.auth:
        auth.bootstrap(settings.admin_key)
    app.state.auth = auth
    broadcaster = FleetBroadcaster(fleet, registry)
    jobs = JobStore(settings.data_root)
    # 도킹 명령 앞에 진입 노드 move 를 끼운다. 현장 레지스트리는 app.state 에서 매번 읽는다 (시험이 바꿔 끼운다).
    jobs.command_expander = lambda site_id, parsed, resolved: expand_docking_approach(app.state.sites)(site_id, parsed, resolved)
    jobs.target_groups = TargetGroups(settings.data_root)   # 목적지 묶음 target 'group:<이름>' (FR-S-15)
    policy_tuner = PolicyTuner(settings.data_root)
    elevator_ctl = ElevatorController(settings, events=events,
                                      lease_path=Path(settings.data_root) / "elevator_leases.json")
    door_ctl = DoorController(settings, events=events)
    robot_events = RobotEventRecorder(fleet, registry, events)

    def elevator_store():
        # 테스트가 registry/data_root 를 바꾸고 app.state.elevators 를 비우면 다시 만든다
        if getattr(app.state, "elevators", None) is None:
            app.state.elevators = ElevatorStore(app.state.settings.data_root, app.state.sites)
        return app.state.elevators

    job_coordinator = JobCoordinator(fleet, registry, jobs, mqtt, elevators=elevator_store,
                                     elevator_ctl=elevator_ctl, site_coordinator=coordinator, events=events,
                                     door_ctl=door_ctl, app_db=appdb, ai=ai)
    job_coordinator.assignment_policy = policy_tuner
    elevator_ctl.add_listener(job_coordinator.on_elevator_state)
    elevator_sim = (BuiltinElevatorSim(settings, elevator_store, lambda: app.state.sites)
                    if settings.elevator_sim else None)

    door_sim = BuiltinDoorSim(settings) if settings.door_sim else None

    presets = PresetStore(settings.data_root)
    battery = BatteryManager(job_coordinator, registry, fleet, jobs, settings.data_root, events=events)
    job_coordinator.battery = battery
    schedules = ScheduleStore(settings.data_root)
    scheduler = Scheduler(schedules, presets, registry, jobs, job_coordinator, events=events)
    allocator = JobAllocator(job_coordinator, ticks=[
        ("battery", battery.tick), ("scheduler", scheduler.tick), ("robot-events", robot_events.tick)])
    app.state.battery, app.state.schedules, app.state.scheduler = battery, schedules, scheduler
    alerts = AlertManager(events, job_coordinator, battery=battery, elevators=elevator_store)
    anomaly_monitor = AnomalyMonitor(
        fleet, registry, ai, alerts, enabled=settings.ai_anomaly,
    )
    webhooks = WebhookManager(events, settings.data_root)
    event_stream = EventStream(events)
    allocator.ticks.append(("alerts", alerts.tick))
    missions = MissionPlanner(appdb, registry, jobs, fleet, job_coordinator.lock, events=events)   # 미션 분해 (FR-S-18)
    job_coordinator.command_listeners.append(missions.on_command_done)   # 재고 추적 (FR-S-19)
    job_coordinator.finish_listeners.append(missions.on_job_finished)    # 미션 완료·보류
    missions.cancel_job = job_coordinator.cancel                         # 미션 취소 (FR-U-11)
    job_coordinator.assignment_recorders.append(assignment_recorder(AssignmentLog(appdb)))   # 배정 근거 (FR-S-25)
    strategy_config = StrategyConfig(appdb)   # 운영 규칙 (FR-A-23)
    job_coordinator.dependency_policy = missions.dependency_policy = strategy_config.predecessor_policy
    missions.retry_sec = lambda: min((strategy_config.dispatch(s.site_id)["pending_retry_sec"]
                                      for s in registry.list_sites()), default=10)
    app.state.strategy_config = strategy_config
    job_coordinator.traffic_policy = strategy_config.traffic_defaults   # 맵 교통 설정이 없는 맵의 기본값 (#37)
    job_coordinator.traffic.site_policy = strategy_config.traffic_defaults
    job_coordinator.allocation_strategy = strategy_config.allocation   # 할당 전략 GREEDY/COST (FR-S-04)
    allocator.ticks.append(("missions", missions.tick))   # PENDING 미션 10초 재시도
    app.state.missions = missions
    allocator.ticks.append(("ai-anomaly", anomaly_monitor.tick))
    faults = FaultManager(mqtt.send_instant, events.record)   # FR-A-22
    allocator.ticks.append(("faults", faults.tick))   # 지속 시간 끝난 주입을 fault.cleared(EXPIRED) 로
    app.state.faults = faults
    overlap = OverlapMonitor(fleet, events.record, registry=registry)   # FR-S-12 겹침 판정 (State 수신마다, 최소 200ms 간격)
    app.state.overlap = overlap
    app.state.alerts, app.state.webhooks, app.state.event_stream = alerts, webhooks, event_stream
    app.state.anomaly_monitor = anomaly_monitor
    app.state.presets = presets
    app.state.allocator = allocator

    app.state.settings = settings
    app.state.copilot = Copilot(enabled=settings.copilot_enabled, api_key=settings.llm_api_key,
                                model=settings.llm_model, timeout_s=settings.copilot_timeout_s)
    app.state.events = events
    app.state.db = appdb
    app.state.training = training
    app.state.models = models
    app.state.datasets = datasets
    app.state.policy_tuner = policy_tuner
    app.state.ai = ai
    app.state.robot_events = robot_events
    app.state.sites = registry
    app.state.fleet = fleet
    app.state.mqtt = mqtt
    app.state.coordinator = coordinator
    app.state.broadcaster = broadcaster
    app.state.jobs = jobs
    app.state.job_coordinator = job_coordinator
    app.state.elevator_ctl = elevator_ctl
    app.state.elevator_sim = elevator_sim
    app.state.door_ctl = door_ctl
    app.state.door_sim = door_sim

    events.start()
    events.record("server.start")
    event_stream.start()
    webhooks.start()
    robot_events.start()
    broadcaster.start()
    coordinator.start()
    job_coordinator.start()
    mqtt.start()
    elevator_ctl.start()
    if elevator_sim is not None:
        elevator_sim.start()
    door_ctl.start()
    if door_sim is not None:
        door_sim.start()
    allocator.start()
    overlap.start()
    log.info("FMS 서버 시작 완료")
    try:
        yield
    finally:
        overlap.stop()
        allocator.stop()
        if door_sim is not None:
            door_sim.stop()
        door_ctl.stop()
        if elevator_sim is not None:
            elevator_sim.stop()
        elevator_ctl.stop()
        mqtt.stop()
        job_coordinator.stop()
        jobs.flush()   # 모아 둔 jobs.json 쓰기 (FMS_JOBS_PERSIST_DELAY)
        coordinator.stop()
        await broadcaster.stop()
        await event_stream.stop()
        webhooks.stop()
        robot_events.stop()
        events.record("server.stop")
        events.stop()
        log.info("FMS 서버 종료")


app = FastAPI(title="FMS Server", version="0.2.0", lifespan=lifespan)
# 인증은 라우터마다 건다 (FMS_AUTH=0 이면 authorize 가 바로 통과시킨다). REST·WebSocket 공통.
_AUTH = [Depends(authorize)]
app.include_router(robots_router, dependencies=_AUTH)
app.include_router(sites_router, dependencies=_AUTH)
app.include_router(locations_router, dependencies=_AUTH)
app.include_router(jobs_router, dependencies=_AUTH)
app.include_router(presets_router, dependencies=_AUTH)
app.include_router(zones_router, dependencies=_AUTH)
app.include_router(map_pixels_router, dependencies=_AUTH)
app.include_router(traffic_router, dependencies=_AUTH)
app.include_router(reservation_router, dependencies=_AUTH)
app.include_router(roadmaps_router, dependencies=_AUTH)
app.include_router(map_points_router, dependencies=_AUTH)
app.include_router(pickup_stations_router, dependencies=_AUTH)
app.include_router(elevators_router, dependencies=_AUTH)
app.include_router(events_router, dependencies=_AUTH)
app.include_router(ops_router, dependencies=_AUTH)
app.include_router(observe_router, dependencies=_AUTH)
app.include_router(auth_router, dependencies=_AUTH)
app.include_router(users_router, dependencies=_AUTH)
app.include_router(charging_router, dependencies=_AUTH)
app.include_router(target_groups_router, dependencies=_AUTH)
app.include_router(inventory_router, dependencies=_AUTH)
app.include_router(missions_router, dependencies=_AUTH)
app.include_router(config_router, dependencies=_AUTH)
app.include_router(experiments_router, dependencies=_AUTH)
app.include_router(training_router, dependencies=_AUTH)
app.include_router(ai_management_router, dependencies=_AUTH)
app.include_router(copilot_router, dependencies=_AUTH)

_ADMIN_HTML = Path(__file__).parent / "static" / "admin.html"
_REACT_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
app.mount("/static", StaticFiles(directory=_ADMIN_HTML.parent), name="static")


def _mount_react_ui(app: FastAPI, dist_dir: Path) -> None:
    if dist_dir.is_dir():
        app.mount("/react", StaticFiles(directory=dist_dir, html=True), name="react")
        return

    @app.get("/react", include_in_schema=False)
    @app.get("/react/", include_in_schema=False)
    @app.get("/react/{asset_path:path}", include_in_schema=False)
    def react_build_missing() -> HTMLResponse:
        return HTMLResponse(
            "<!doctype html><html lang='ko'><meta charset='utf-8'>"
            "<title>React 화면 빌드 필요</title>"
            "<main><h1>React 화면을 아직 빌드하지 않았습니다.</h1>"
            "<p>저장소 루트의 frontend 디렉터리에서 "
            "<code>npm ci &amp;&amp; npm run build</code>를 실행한 뒤 "
            "FMS를 다시 시작해 주세요.</p></main></html>",
            status_code=503,
        )


_mount_react_ui(app, _REACT_DIST)


def _mount_root_ui(app: FastAPI, dist_dir: Path) -> None:
    """`/` 는 React 화면으로 보낸다 (브라우저가 '#jobs' 같은 해시를 그대로 이어 준다).

    React 를 빌드하지 않은 PC(클론 직후, Docker 이미지)에서는 옛 static 화면을 낸다. `/legacy` 는 항상 옛 화면이다.
    """
    built = (dist_dir / "index.html").is_file()

    @app.get("/", include_in_schema=False)
    def root_page() -> Response:
        return RedirectResponse("/react/") if built else FileResponse(_ADMIN_HTML)

    @app.get("/legacy", include_in_schema=False)
    def legacy_page() -> FileResponse:
        return FileResponse(_ADMIN_HTML)


_mount_root_ui(app, _REACT_DIST)


@app.get("/health")
def health(request: Request) -> dict:
    fleet = request.app.state.fleet
    mqtt = request.app.state.mqtt
    registry = request.app.state.sites
    return {
        "status": "ok",
        "mqtt_connected": mqtt.connected,
        "robots_known": len(fleet.all()),
        "sites": len(registry.list_sites()),
        "jobs": len(request.app.state.jobs.list()),
    }
