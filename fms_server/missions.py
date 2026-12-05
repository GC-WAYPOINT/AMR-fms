"""미션 분해 · 재고 잠금 (FR-S-18, 설계서 UC-S11 · 6.2-24 · FN-18~21).

운영자는 유형·자재·대상 스테이션·우선순위·납기만 정한다. 꺼낼 컨테이너, 놓을 슬롯, 작업 순서는 여기서 정한다.

- 템플릿: 공급 = [보관 슬롯 PICK → 스테이션 DROP], 회수 = [스테이션 PICK → 빈 버퍼 DROP],
  반환 = [스테이션 PICK → 빈 보관 슬롯 DROP], 교체 = 회수 → 공급 (공급 작업이 회수 작업을 선행으로 가진다).
  교체에서 스테이션이 비어 있으면 회수를 만들지 않는다. 공급인데 스테이션(용량 1)에 빈 박스(EMPTY)가
  놓여 있으면 그 박스의 회수를 선행으로 붙인다 (설계서 6.2-24).
- 선택: 후보마다 비용 = 이동 시간 + λ·혼잡·이동 시간 + μ·대기열(초). 가장 낮은 것을 고르고 1·2위를 `mission.picks` 에 남긴다.
  이동 시간은 현장에서 그 맵에 있는 로봇들의 평균 위치 → PICK → DROP 직선 거리를 평균 속도로 나눈 근사다.
  혼잡(0~1)은 AI-1 예측이다. 연결 전에는 0 이다 (`congestion` 인자).
  대기열은 그 location 을 목적지로 가진 끝나지 않은 작업 수다.
  납기까지 URGENT_SEC 미만이면 이동 시간에 URGENT_TRAVEL_WEIGHT 를 곱한다 (UC-S11 ③a, 가까운 후보를 더 강하게 선호).
- 잠금: InventoryStore.lock 으로 컨테이너·슬롯을 한 번에 잡는다. 이미 잡혀 있으면 다시 고른다.
- 작업: PICK·DROP 두 명령짜리 게시판 작업(auto_assign)을 만들고 `mission_job` 에 연결한다.
  선행이 있는 작업은 `depends_on` 으로 만들어 blocked 로 두고, 선행이 success 면 pending 으로 풀린다 (FR-S-20).
- 후보가 없으면 미션은 PENDING(사유 NO_STOCK·NO_FREE_SLOT)으로 남고 `tick` 이 10초마다 다시 분해한다.
- 취소 (FR-U-11, 6.2-10): 미션을 CANCELED·잠금 해제하고 끝나지 않은 하위 작업을 모두 취소한다 (실행 중이면
  코디네이터가 CANCEL_ORDER). 로봇이 이미 컨테이너를 실었으면 가장 가까운 빈 버퍼에 내려놓는 정리 작업(drop 하나,
  같은 로봇 지정, 우선순위 5)을 만든다. 정리 작업은 미션과 분리돼 mission_job 에 넣지 않는다.
- 추적 (FR-S-19, 6.2-25): 코디네이터가 pickup·drop 명령 완료를 알리면(`on_command_done`) payload_id 컨테이너의
  위치를 바꾸고 이력을 남긴다. 기록과 다르면 `inventory.mismatch` 경보. 작업이 끝나면(`on_job_finished`) 미션 상태:
  작업이 모두 success 면 COMPLETED·잠금 해제, 실패·취소면 선행 실패 정책에 따라 ON_HOLD(HOLD) 또는 FAILED·잠금 해제
  (CASCADE_CANCEL). 재시도한 작업은 retry_of 를 따라가 원래 미션 작업 자리로 본다.

락 순서: JobCoordinator.lock -> LocationStore._lock -> AppDb.lock. location 목록은 먼저 읽고,
DB 트랜잭션 안에서는 다른 락을 잡지 않는다. 작업 생성(JobStore)은 DB 트랜잭션 밖에서 한다.
"""
from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from common.map_annotations import LocationType
from fms_server.appdb import AppDb, iso
from fms_server.inventory import InventoryStore
from fms_server import task as task_module
from fms_server.task import JobError, JobNotFound, JobStatus, _parse_command, resolve_steps

log = logging.getLogger("fms.missions")

SUPPLY, RETRIEVE, RETURN, EXCHANGE = "SUPPLY", "RETRIEVE", "RETURN", "EXCHANGE"
MISSION_TYPES = (SUPPLY, RETRIEVE, RETURN, EXCHANGE)
NO_STOCK, NO_FREE_SLOT = "NO_STOCK", "NO_FREE_SLOT"

STORAGE = LocationType.STORAGE.value
STATION = LocationType.STATION.value
BUFFER = LocationType.BUFFER.value

# 비용 기본값. 정책 설정(FR-A-12)이 생기면 strategy_config 에서 읽는다.
ROBOT_SPEED = 0.5           # m/s, 이동 시간 근사용 평균 속도
CONGESTION_LAMBDA = 0.8     # strategy_config.congestion_lambda 기본값
QUEUE_SEC = 30.0            # μ: 대기열 작업 1건당 더하는 초
RETRY_SEC = 10.0            # strategy_config.pending_retry_sec 기본값
PICK_SEC = DROP_SEC = 5.0   # PICK·DROP action 시간
LOCK_ATTEMPTS = 3           # 잠금 충돌 때 다시 고르는 횟수
URGENT_SEC = 300.0          # 납기까지 이 시간 미만이면 촉박 (UC-S11 ③a, 기준은 설계서에 없어 가정값)
URGENT_TRAVEL_WEIGHT = 2.0  # 촉박할 때 이동 시간 가중치


class MissionError(Exception):
    """요청이 잘못됨 (HTTP 422)."""


class MissionNotFound(Exception):
    """없는 미션 (HTTP 404)."""


class MissionConflict(MissionError):
    """지금 상태로는 할 수 없음 — 이미 분해된 미션 등 (HTTP 409)."""


@dataclass
class Candidate:
    """선택 후보 하나. name 은 컨테이너 id 또는 슬롯(location) 이름."""

    name: str
    location: str
    cost: float
    travel: float
    congestion: float
    queue: float

    def to_dict(self) -> dict:
        return {"name": self.name, "location": self.location, "cost": round(self.cost, 3),
                "travel": round(self.travel, 3), "congestion": round(self.congestion, 3),
                "queue": round(self.queue, 3)}


@dataclass
class Choice:
    """선택 결과와 근거 (1위, 2위, 후보 수)."""

    chosen: Optional[Candidate]
    runner_up: Optional[Candidate] = None
    candidates: int = 0

    def to_dict(self) -> dict:
        return {"chosen": self.chosen.to_dict() if self.chosen else None,
                "runner_up": self.runner_up.to_dict() if self.runner_up else None,
                "candidates": self.candidates}


@dataclass
class _Context:
    site_id: str
    map_id: str
    locations: dict                  # 이름 -> NamedLocation
    origin: Optional[tuple]          # 로봇 평균 위치 (없으면 None)
    queue: dict                      # location 이름 -> 끝나지 않은 작업 수
    excluded: set = field(default_factory=set)   # 잠금 충돌로 뺀 후보 이름
    travel_weight: float = 1.0       # 납기가 촉박하면 URGENT_TRAVEL_WEIGHT


@dataclass
class _Step:
    """작업 하나: container 를 pick 에서 들어 drop 에 놓는다. after 는 선행 step 번호."""

    container_id: str
    pick: str
    drop: str
    after: tuple = ()


@dataclass
class _Plan:
    steps: list
    containers: list
    slots: list
    picks: dict


class MissionPlanner:
    def __init__(self, db: AppDb, registry, jobs, fleet, lock, *,
                 congestion: Optional[Callable[[str, str, str], float]] = None,
                 clock: Callable[[], float] = time.time, events=None) -> None:
        """lock 은 JobCoordinator.lock — 잠금·작업 생성을 배정 루프와 직렬화한다. events 는 EventLog (없으면 안 남긴다)."""
        self._db = db
        self._inventory = InventoryStore(db)
        self._registry = registry
        self._jobs = jobs
        self._fleet = fleet
        self._lock = lock
        self._congestion = congestion
        self._clock = clock
        self._events = events
        self._next_retry = 0.0
        self.cancel_job: Optional[Callable] = None   # JobCoordinator.cancel (main 이 건다, 미션 취소 FR-U-11)
        self.dependency_policy: Optional[Callable] = None   # fn(site_id) 선행 실패 정책 (운영 규칙 FR-A-23)
        self.retry_sec: Optional[Callable] = None          # fn() PENDING 재분해 주기 초 (운영 규칙)

    # -- 미션 ----------------------------------------------------------------

    def create(self, site_id: str, mission_type: str, station: str, *, item_code: Optional[str] = None,
               priority: int = 3, due_at: Optional[float] = None, requested_by: Optional[int] = None) -> dict:
        """미션을 접수하고 바로 분해한다. 후보가 없으면 PENDING 으로 남는다."""
        m = self._validate(site_id, mission_type, station, item_code, priority, due_at)
        with self._db.transaction() as conn:
            mission_id = conn.execute(
                "INSERT INTO mission (site_id, map_id, mission_type, item_id, station_location_id, priority,"
                " due_at, status, requested_by) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)",
                (site_id, m["map_id"], mission_type, m["item_id"], station, priority, due_at, requested_by)).lastrowid
        log.info("미션 접수: %s %s %s (스테이션 %s)", mission_id, site_id, mission_type, station)
        return self.decompose(mission_id)

    def preview(self, site_id: str, mission_type: str, station: str, *, item_code: Optional[str] = None,
                priority: int = 3, due_at: Optional[float] = None) -> dict:
        """미리보기 (API-164): 같은 검증·선택을 잠금·저장 없이 한다. 요청 순간 재고가 바뀌면 결과가 다를 수 있다."""
        mission = self._validate(site_id, mission_type, station, item_code, priority, due_at)
        with self._lock:
            ctx = self._context(mission)
            plan, reason = self._plan(mission, ctx)
        if plan is not None:
            plan.picks["travel_weight"] = ctx.travel_weight
        steps = [] if plan is None or reason else [
            {"container_id": s.container_id, "from": s.pick, "to": s.drop,
             "depends_on": list(s.after)} for s in plan.steps]
        return {"feasible": reason is None, "reason": reason, "picks": plan.picks if plan else None,
                "steps": steps}

    def _validate(self, site_id: str, mission_type: str, station: str, item_code: Optional[str],
                  priority: int, due_at: Optional[float]) -> dict:
        """요청 검증. 통과하면 분해에 쓰는 미션 값(저장 전)을 돌려준다."""
        if mission_type not in MISSION_TYPES:
            raise MissionError(f"알 수 없는 미션 유형: {mission_type} (가능: {', '.join(MISSION_TYPES)})")
        if isinstance(priority, bool) or not isinstance(priority, int) or not 1 <= priority <= 5:
            raise MissionError("우선순위는 1~5 정수여야 한다")
        if due_at is not None and (isinstance(due_at, bool) or not isinstance(due_at, (int, float))
                                   or not math.isfinite(due_at)):
            raise MissionError("납기는 epoch 초여야 한다")
        locations = {loc.name: loc for loc in self._registry.location_store(site_id).list()}
        target = locations.get(station)
        if target is None:
            raise MissionError(f"현장에 없는 스테이션: {station}")
        if target.type != STATION:
            raise MissionError(f"{station} 은 스테이션 용도가 아니다 (용도 {target.type})")
        item_id = None
        if mission_type in (SUPPLY, EXCHANGE):
            if not item_code:
                raise MissionError("공급·교체 미션에는 자재 코드가 필요하다")
            rows = self._db.query("SELECT item_id FROM item WHERE item_code = ?", (item_code,))
            if not rows:
                raise MissionError(f"등록되지 않은 자재 코드: {item_code}")
            item_id = rows[0][0]
        elif not self._db.query("SELECT 1 FROM container WHERE site_id = ? AND location_id = ?", (site_id, station)):
            raise MissionConflict(f"{station} 에 가져갈 컨테이너가 없다")   # 설계서 ERR-4013 (409)
        return {"mission_id": None, "site_id": site_id, "map_id": target.map_id, "mission_type": mission_type,
                "item_id": item_id, "station_location_id": station, "priority": priority, "due_at": due_at}

    def cancel(self, mission_id: int, *, actor: Optional[str] = None) -> dict:
        """미션 취소. 이미 끝난 미션이면 MissionConflict (ERR-4001)."""
        if self.cancel_job is None:
            raise MissionError("작업 취소 경로가 연결되지 않았다")
        with self._lock:
            mission = self.get(mission_id)
            if mission["status"] not in ("PENDING", "IN_PROGRESS", "ON_HOLD"):
                raise MissionConflict(f"미션 {mission_id} 은 이미 {mission['status']} 이다")
            site_id = mission["site_id"]
            current = [self._latest(link["job_id"]) for link in mission["jobs"]]
            loaded = [tuple(r) for r in self._db.query(
                "SELECT container_id, robot_id FROM container WHERE reserved_mission_id = ? AND robot_id IS NOT NULL",
                (mission_id,))]
            # 먼저 미션을 닫는다: 작업 종료 리스너(on_job_finished)가 ON_HOLD 로 바꾸지 않게.
            self._close(mission_id, "CANCELED", "info", actor=actor)
            canceled = []
            for job in reversed([j for j in current if j is not None]):   # 후속부터 (선행 실패 경고가 남지 않게)
                if job.status.terminal or job.status == JobStatus.CANCELING:
                    continue
                try:
                    self.cancel_job(job.job_id, actor=actor, reason=f"미션 {mission_id} 취소")
                    canceled.append(job.job_id)
                except JobError as exc:   # 그 사이 연쇄 취소 등으로 끝났다
                    log.info("미션 %s 취소: 작업 %s 건너뜀 (%s)", mission_id, job.job_id, exc)
            cleanup, warnings = [], []
            for container_id, robot_id in loaded:
                job, warning = self._cleanup_drop(site_id, container_id, robot_id)
                if job is not None:
                    cleanup.append(job.job_id)
                if warning:
                    warnings.append(warning)
                    self._event("mission.cleanup_needed", "warning", site_id=site_id, mission_id=mission_id,
                                robot_id=robot_id, container_id=container_id, message=warning,
                                alert_key=container_id)
        log.info("미션 %s 취소: 작업 %s, 정리 %s", mission_id, canceled, cleanup)
        return {"mission_id": mission_id, "status": "CANCELED", "canceled_jobs": canceled,
                "cleanup_jobs": cleanup, "warnings": warnings}

    def _cleanup_drop(self, site_id: str, container_id: str, robot_id: str):
        """로봇에 실린 컨테이너를 가장 가까운 빈 버퍼에 내려놓는 정리 작업. (작업, 경고)."""
        try:
            map_id = self._registry.get_site(site_id).robots[robot_id].map_id
        except Exception:
            return None, f"{robot_id} 의 맵을 알 수 없어 {container_id} 정리 작업을 만들지 못했다 — 운영자 확인 필요"
        record = self._fleet.get(robot_id)
        pose = (record.state.pose.x, record.state.pose.y) if record is not None and record.state is not None else None
        taken = self._occupied(site_id) | {c.target for j in self._jobs.list(site_id) if not j.status.terminal
                                            for c in j.commands if c.kind == "drop"}
        buffers = [loc for loc in self._registry.location_store(site_id).list()
                   if loc.type == BUFFER and loc.map_id == map_id and loc.name not in taken]
        if not buffers:
            return None, f"빈 버퍼가 없어 {robot_id} 위 {container_id} 를 내려놓을 곳이 없다 — 운영자 확인 필요"
        target = min(buffers, key=lambda loc: (math.hypot(loc.x - pose[0], loc.y - pose[1]) if pose else 0, loc.name))
        commands = [{"type": "drop", "target": target.name, "duration": DROP_SEC, "params": {"payload_id": container_id}}]
        try:
            resolved = resolve_steps([_parse_command(c) for c in commands], site_id, self._registry)
            job = self._jobs.create(site_id, commands, robot_id, auto_assign=True, resolved_steps=resolved, priority=5)
        except JobError as exc:
            return None, f"{container_id} 정리 작업 생성 실패: {exc} — 운영자 확인 필요"
        log.info("정리 작업 %s: %s 의 %s -> %s", job.job_id, robot_id, container_id, target.name)
        return job, None

    def get(self, mission_id: int) -> dict:
        rows = self._db.query(
            "SELECT m.*, i.item_code FROM mission m LEFT JOIN item i ON i.item_id = m.item_id"
            " WHERE m.mission_id = ?", (mission_id,))
        if not rows:
            raise MissionNotFound(f"미션 {mission_id} 없음")
        mission = dict(rows[0])
        mission["picks"] = json.loads(mission["picks"]) if mission["picks"] else None
        mission["jobs"] = [dict(r) for r in self._db.query(
            "SELECT job_id, seq, container_id FROM mission_job WHERE mission_id = ? ORDER BY seq", (mission_id,))]
        return mission

    # -- 분해 (FN-18) -----------------------------------------------------------

    def decompose(self, mission_id: int, dry_run: bool = False) -> dict:
        """템플릿 전개 · 선택 · 잠금 · 작업 생성. dry_run 이면 고르기만 하고 잠그거나 만들지 않는다 (미리보기)."""
        with self._lock:
            mission = self.get(mission_id)
            if mission["status"] != "PENDING":
                raise MissionConflict(f"미션 {mission_id} 은 이미 {mission['status']} 이다")
            ctx = self._context(mission)
            for _ in range(LOCK_ATTEMPTS):
                plan, reason = self._plan(mission, ctx)
                plan.picks["travel_weight"] = ctx.travel_weight   # 납기 촉박 가중 (UC-S11 ③a)
                if reason or dry_run:
                    break
                if self._inventory.lock(mission_id, mission["site_id"], plan.containers, plan.slots):
                    break
                # 다른 미션이 먼저 잡았다 — 고른 것을 빼고 다시 (UC-S11 ④a)
                ctx.excluded.update(plan.containers)
                ctx.excluded.update(s for s in plan.slots if s != mission["station_location_id"])
            else:
                # 고를 때마다 다른 미션이 먼저 잡았다. 남은 후보가 없는 것과 같게 본다.
                reason = NO_STOCK if mission["mission_type"] in (SUPPLY, EXCHANGE) else NO_FREE_SLOT
            if reason:
                if not dry_run:
                    self._set_pending(mission_id, reason)
                    mission = self.get(mission_id)
                return {"mission": mission, "status": "PENDING", "reason": reason,
                        "picks": plan.picks if plan else None}
            if dry_run:
                return {"mission": mission, "status": "PREVIEW", "reason": None, "picks": plan.picks,
                        "steps": [s.__dict__ for s in plan.steps]}
            try:
                created = self._create_jobs(mission, plan)
            except Exception:
                self._inventory.unlock(mission_id)
                raise
            try:
                self._link(mission_id, created, plan)
            except Exception:
                # 같은 락 안이라 아직 배정되지 않았다. 미션 없는 작업이 컨테이너를 옮기지 않게 지운다.
                for job in reversed(created):   # 후속부터 (기다리는 작업이 있는 선행은 지울 수 없다)
                    self._jobs.delete(job.job_id)
                self._inventory.unlock(mission_id)
                raise
            log.info("미션 분해: %s → 작업 %s", mission_id, ", ".join(j.job_id for j in created))
            return {"mission": self.get(mission_id), "status": "IN_PROGRESS", "reason": None,
                    "picks": plan.picks}

    def _link(self, mission_id: int, created: list, plan: "_Plan") -> None:
        """작업을 미션에 연결하고 미션을 IN_PROGRESS 로. 선후관계는 작업의 depends_on 에 이미 있다."""
        with self._db.transaction() as conn:
            for seq, (job, step) in enumerate(zip(created, plan.steps), start=1):
                conn.execute("INSERT INTO mission_job (mission_id, job_id, seq, container_id) VALUES (?, ?, ?, ?)",
                             (mission_id, job.job_id, seq, step.container_id))
            conn.execute(
                "UPDATE mission SET status = 'IN_PROGRESS', pending_reason = NULL, picks = ?,"
                " started_at = ((julianday('now') - 2440587.5) * 86400.0) WHERE mission_id = ?",
                (json.dumps(plan.picks, ensure_ascii=False), mission_id))

    def tick(self, now: Optional[float] = None) -> None:
        """PENDING 미션을 RETRY_SEC 마다 다시 분해한다 (allocator 1초 루프의 tick)."""
        now = self._clock() if now is None else now
        if now < self._next_retry:
            return
        try:
            period = float(self.retry_sec()) if self.retry_sec is not None else RETRY_SEC
        except Exception:
            period = RETRY_SEC
        self._next_retry = now + period
        pending = [r[0] for r in self._db.query(
            "SELECT mission_id FROM mission WHERE status = 'PENDING' ORDER BY priority DESC, created_at, mission_id")]
        for mission_id in pending:
            try:
                self.decompose(mission_id)
            except (MissionError, MissionNotFound, JobError) as exc:
                log.warning("미션 %s 재시도 실패: %s", mission_id, exc)

    # -- 추적 · 미션 상태 (FR-S-19) -------------------------------------------------
    # 코디네이터 리스너. 코디네이터 락 안(paho 스레드)에서 불린다.

    def on_command_done(self, job, index: int, command) -> None:
        """pickup·drop 명령이 끝났다 — payload_id 컨테이너 위치를 바꾼다 (FN-26). 같은 보고가 다시 와도 결과가 같다."""
        cid = (command.params or {}).get("payload_id")
        if not cid or not job.robot_id or not command.target:
            return
        known = self._db.query("SELECT 1 FROM container WHERE container_id = ? AND site_id = ?", (cid, job.site_id))
        if not known and self._mission_of(job.job_id) is None:
            return   # 재고에 없는 payload (재고와 무관한 일반 작업)
        if command.kind == "pickup":
            mismatch = self._inventory.apply_pick(job.site_id, cid, job.robot_id, command.target, job.job_id)
            kind = "inventory.picked"
        else:
            try:
                loc_type = self._registry.location_store(job.site_id).get(command.target).type
            except Exception:
                loc_type = None
            mismatch = self._inventory.apply_drop(job.site_id, cid, job.robot_id, command.target, loc_type, job.job_id)
            kind = "inventory.dropped"
        self._event(kind, site_id=job.site_id, job_id=job.job_id, robot_id=job.robot_id, container_id=cid,
                    location=command.target)
        if mismatch:
            log.warning("재고 불일치: %s", mismatch)
            self._event("inventory.mismatch", "warning", site_id=job.site_id, job_id=job.job_id,
                        robot_id=job.robot_id, container_id=cid, message=mismatch, alert_key=cid)

    def on_job_finished(self, job) -> None:
        """작업이 끝났다 — 그 작업이 속한 미션의 상태를 정한다 (6.2-26)."""
        mission_id = self._mission_of(job.job_id)
        if mission_id is None:
            return
        rows = self._db.query("SELECT status, site_id FROM mission WHERE mission_id = ?", (mission_id,))
        if not rows or rows[0][0] not in ("IN_PROGRESS", "ON_HOLD"):
            return
        status = rows[0][0]
        links = [r[0] for r in self._db.query("SELECT job_id FROM mission_job WHERE mission_id = ? ORDER BY seq",
                                              (mission_id,))]
        current = [self._latest(j) for j in links]
        states = [j.status if j is not None else None for j in current]
        if all(s == JobStatus.SUCCESS for s in states):
            self._close(mission_id, "COMPLETED", "info")
        elif job.status in (JobStatus.FAILED, JobStatus.CANCELED):
            latest = self._latest(job.job_id)
            if latest is not None and latest.job_id != job.job_id and not latest.status.terminal:
                return   # 이미 재시도 작업이 이어 간다 (장애 재배정 FR-S-10 은 복제를 먼저 만든다)
            if task_module.dependency_policy(self.dependency_policy, job.site_id) == task_module.DEPENDENCY_CASCADE:
                self._close(mission_id, "FAILED", "error", job_id=job.job_id)
            elif status != "ON_HOLD":
                self._set_status(mission_id, "ON_HOLD")
                self._event("mission.on_hold", "warning", site_id=job.site_id, mission_id=mission_id,
                            job_id=job.job_id, alert_key=f"M{mission_id}",
                            message=f"미션 {mission_id}: 작업 {job.job_id} {job.status.value} — 운영자 확인 필요")
        elif status == "ON_HOLD" and not any(s in (JobStatus.FAILED, JobStatus.CANCELED) for s in states):
            self._set_status(mission_id, "IN_PROGRESS")   # 재시도한 작업이 이어 가고 있다

    def _close(self, mission_id: int, status: str, severity: str, **data) -> None:
        with self._db.transaction() as conn:   # 상태와 잠금 해제를 함께 (완료됐는데 잠금이 남는 일이 없게)
            conn.execute("UPDATE mission SET status = ?, finished_at = ((julianday('now') - 2440587.5) * 86400.0)"
                         " WHERE mission_id = ?", (status, mission_id))
            self._inventory.unlock(mission_id, conn)
        site = self._db.query("SELECT site_id FROM mission WHERE mission_id = ?", (mission_id,))[0][0]
        log.info("미션 %s -> %s", mission_id, status)
        self._event(f"mission.{status.lower()}", severity, site_id=site, mission_id=mission_id, **data)

    def _set_status(self, mission_id: int, status: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("UPDATE mission SET status = ? WHERE mission_id = ?", (status, mission_id))
        log.info("미션 %s -> %s", mission_id, status)

    def _mission_of(self, job_id: str) -> Optional[int]:
        """job_id(또는 그것이 재시도한 원본)가 속한 미션."""
        for _ in range(20):   # 재시도 사슬 상한
            row = self._db.query("SELECT mission_id FROM mission_job WHERE job_id = ?", (job_id,))
            if row:
                return row[0][0]
            try:
                job_id = self._jobs.get(job_id).retry_of
            except JobNotFound:
                return None
            if not job_id:
                return None
        return None

    def _latest(self, job_id: str):
        """미션 작업 자리의 지금 작업: 재시도했으면 가장 마지막 재시도 작업."""
        try:
            job = self._jobs.get(job_id)
        except JobNotFound:
            return None
        for _ in range(20):
            retries = [j for j in self._jobs.list(job.site_id) if j.retry_of == job.job_id]
            if not retries:
                return job
            job = max(retries, key=lambda j: (j.created_at, j.job_id))
        return job

    def _event(self, kind: str, severity: str = "info", **data) -> None:
        if self._events is not None:
            self._events.record(kind, severity=severity, **data)

    # -- 선택 (FN-19 · FN-20) ---------------------------------------------------

    def select_container(self, item_id: int, ctx: _Context, drop: str) -> Choice:
        """꺼낼 컨테이너: 자재 일치 · STORED · 잠금 없음 · 로봇에 실리지 않음 · 이 맵의 보관 슬롯에 있음."""
        rows = self._db.query(
            "SELECT container_id, location_id FROM container WHERE site_id = ? AND item_id = ? AND status = 'STORED'"
            " AND reserved_mission_id IS NULL AND robot_id IS NULL AND location_id IS NOT NULL",
            (ctx.site_id, item_id))
        candidates = []
        for cid, loc in rows:
            if cid in ctx.excluded or not self._on_map(ctx, loc, STORAGE):
                continue
            candidates.append(self._candidate(ctx, cid, pick=loc, drop=drop, target=loc))
        return _choose(candidates)

    def select_slot(self, role: str, ctx: _Context, pick: str) -> Choice:
        """놓을 빈 슬롯: 용도 일치 · 이 맵 · 컨테이너 없음 · 잠금 없음."""
        occupied = self._occupied(ctx.site_id)
        candidates = []
        for name, loc in ctx.locations.items():
            if loc.type != role or loc.map_id != ctx.map_id or name in occupied or name in ctx.excluded:
                continue
            candidates.append(self._candidate(ctx, name, pick=pick, drop=name, target=name))
        return _choose(candidates)

    # -- 내부 -----------------------------------------------------------------

    def _plan(self, mission: dict, ctx: _Context) -> tuple[Optional[_Plan], Optional[str]]:
        station = mission["station_location_id"]
        kind = mission["mission_type"]
        if kind in (RETURN, RETRIEVE):
            cid = self._station_container(ctx, station)
            if cid is None:
                return _Plan([], [], [], {"container": None}), NO_STOCK
            return self._plan_move_out(ctx, station, cid, STORAGE if kind == RETURN else BUFFER)
        # SUPPLY · EXCHANGE
        if self._db.query("SELECT 1 FROM slot_lock WHERE site_id = ? AND location_id = ?", (ctx.site_id, station)):
            # 다른 미션이 이 스테이션으로 무언가를 가져오는 중
            return _Plan([], [], [], {"station": "locked"}), NO_FREE_SLOT
        retrieve: Optional[_Plan] = None
        if station in self._occupied(ctx.site_id):
            cid = self._station_container(ctx, station, empty_only=kind == SUPPLY)
            if cid is None:
                # 공급인데 자재가 남은 박스이거나, 그 박스가 로봇에 실렸거나 다른 미션이 잡았다
                return _Plan([], [], [], {"station": "occupied"}), NO_FREE_SLOT
            retrieve, reason = self._plan_move_out(ctx, station, cid, BUFFER)
            if reason:
                return _Plan([], [], [], {"retrieve": retrieve.picks}), reason
        choice = self.select_container(mission["item_id"], ctx, drop=station)
        picks = {"container": choice.to_dict()}
        if retrieve is not None:
            picks["retrieve"] = retrieve.picks
        if choice.chosen is None:
            return _Plan([], [], [], picks), NO_STOCK
        cid = choice.chosen.name
        supply = _Step(cid, pick=choice.chosen.location, drop=station)
        if retrieve is None:
            return _Plan([supply], [cid], [station], picks), None
        supply.after = (0,)   # 회수 → 공급 (depends_on)
        return _Plan(retrieve.steps + [supply], retrieve.containers + [cid], retrieve.slots + [station], picks), None

    def _plan_move_out(self, ctx: _Context, station: str, cid: str, role: str) -> tuple[_Plan, Optional[str]]:
        """스테이션의 컨테이너 cid 를 role(보관·버퍼) 용도의 빈 슬롯으로 옮기는 작업 하나."""
        choice = self.select_slot(role, ctx, pick=station)
        picks = {"container": {"chosen": {"name": cid, "location": station}}, "slot": choice.to_dict()}
        if choice.chosen is None:
            return _Plan([], [], [], picks), NO_FREE_SLOT
        slot = choice.chosen.name
        return _Plan([_Step(cid, pick=station, drop=slot)], [cid], [slot], picks), None

    def _station_container(self, ctx: _Context, station: str, empty_only: bool = False) -> Optional[str]:
        """스테이션에 놓인, 잠기지 않은 컨테이너 id. empty_only 면 빈 박스(EMPTY)만."""
        sql = ("SELECT container_id FROM container WHERE site_id = ? AND location_id = ? AND robot_id IS NULL"
               " AND reserved_mission_id IS NULL")
        if empty_only:
            sql += " AND status = 'EMPTY'"
        rows = self._db.query(sql, (ctx.site_id, station))
        if not rows or rows[0][0] in ctx.excluded:
            return None
        return rows[0][0]

    def _context(self, mission: dict) -> _Context:
        site_id, map_id = mission["site_id"], mission["map_id"]
        locations = {loc.name: loc for loc in self._registry.location_store(site_id).list()}
        points = []
        for rid, assignment in self._registry.get_site(site_id).robots.items():
            record = self._fleet.get(rid)
            if assignment.map_id == map_id and record is not None and record.state is not None:
                points.append((record.state.pose.x, record.state.pose.y))
        origin = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)) if points else None
        queue: dict[str, int] = {}
        for job in self._jobs.list(site_id):
            if job.status.terminal:
                continue
            for target in {c.target for c in job.commands if getattr(c, "target", None)}:
                queue[target] = queue.get(target, 0) + 1
        urgent = mission["due_at"] is not None and mission["due_at"] - self._clock() < URGENT_SEC
        return _Context(site_id, map_id, locations, origin, queue,
                        travel_weight=URGENT_TRAVEL_WEIGHT if urgent else 1.0)

    def _candidate(self, ctx: _Context, name: str, *, pick: str, drop: str, target: str) -> Candidate:
        p, d = ctx.locations[pick], ctx.locations[drop]
        distance = math.hypot(d.x - p.x, d.y - p.y)
        if ctx.origin is not None:
            distance += math.hypot(p.x - ctx.origin[0], p.y - ctx.origin[1])
        travel = distance / ROBOT_SPEED
        congestion = 0.0
        if self._congestion is not None:
            congestion = CONGESTION_LAMBDA * max(0.0, min(1.0, self._congestion(ctx.site_id, ctx.map_id, target))) * travel
        queue = QUEUE_SEC * ctx.queue.get(target, 0)
        return Candidate(name, target, ctx.travel_weight * travel + congestion + queue, travel, congestion, queue)

    def _on_map(self, ctx: _Context, name: str, role: str) -> bool:
        loc = ctx.locations.get(name)
        return loc is not None and loc.type == role and loc.map_id == ctx.map_id

    def _occupied(self, site_id: str) -> set:
        """컨테이너가 놓였거나 미션이 잡은 location 이름."""
        rows = self._db.query(
            "SELECT location_id FROM container WHERE site_id = ? AND location_id IS NOT NULL"
            " UNION SELECT location_id FROM slot_lock WHERE site_id = ?", (site_id, site_id))
        return {r[0] for r in rows}

    def _create_jobs(self, mission: dict, plan: _Plan) -> list:
        site_id = mission["site_id"]
        # 좌표를 모두 먼저 잡는다. 중간에 실패해서 작업 일부만 남는 일이 없게 한다.
        prepared = []
        for step in plan.steps:
            commands = [
                {"type": "pickup", "target": step.pick, "duration": PICK_SEC, "params": {"payload_id": step.container_id}},
                {"type": "drop", "target": step.drop, "duration": DROP_SEC, "params": {"payload_id": step.container_id}},
            ]
            prepared.append((step, commands, resolve_steps([_parse_command(c) for c in commands], site_id, self._registry)))
        created = []
        try:
            for step, commands, resolved in prepared:
                created.append(self._jobs.create(site_id, commands, auto_assign=True, resolved_steps=resolved,
                                                 priority=mission["priority"], deadline=iso(mission["due_at"]),
                                                 depends_on=[created[i].job_id for i in step.after]))
        except Exception:
            # 앞서 만든 작업(교체의 회수 등)이 미션 없이 남아 배정되지 않게 지운다. 같은 락 안이라 아직 배정 전이다.
            for job in reversed(created):   # 후속부터
                self._jobs.delete(job.job_id)
            raise
        return created

    def _set_pending(self, mission_id: int, reason: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("UPDATE mission SET pending_reason = ? WHERE mission_id = ?", (reason, mission_id))


def _choose(candidates: list) -> Choice:
    ranked = sorted(candidates, key=lambda c: (c.cost, c.name))
    return Choice(ranked[0] if ranked else None, ranked[1] if len(ranked) > 1 else None, len(ranked))
