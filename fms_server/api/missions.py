"""미션 REST 라우터 — 미션 요청·미리보기 (FR-U-08, 설계서 API-161·164).

    POST /api/v1/sites/{site_id}/missions                 {mission_type, station, item_code?, priority?, due_at?}
                                                          201 {mission_id, status, pending_reason, jobs[], inbound_count}
    POST /api/v1/sites/{site_id}/missions/{id}/cancel     {} → {mission_id, status, canceled_jobs, cleanup_jobs, warnings}
                                                          (FR-U-11, API-163). 이미 끝난 미션 409(ERR-4001)
    GET  /api/v1/sites/{site_id}/missions                 ?page&size&status&mission_type&station&run_id&from&to
                                                          → {items[], page, size, total} (FR-U-09, API-160)
    GET  /api/v1/sites/{site_id}/missions/{id}            → 미션 + jobs[] + picks + eta + due_slack_s (FR-U-19, API-162)
    POST /api/v1/sites/{site_id}/missions/preview         요청과 같은 본문 → {feasible, reason, picks, steps[]} (API-164, 잠금·저장 없음)

location 은 현장마다 이름으로 가리키므로 설계서의 `/missions` 를 현장 경로 아래에 두고, 스테이션은 이름(`station`)으로
받는다. map_id 는 스테이션의 맵으로 정한다. 분해는 `MissionPlanner` ([docs/architecture.md](미션 분해)).
시각은 기존 REST 처럼 ISO 8601 UTC 문자열 (DB 는 epoch 초).
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, StrictInt

from fms_server.appdb import iso
from fms_server.auth import resolve_identity
from fms_server.missions import MissionConflict, MissionError, MissionNotFound
from fms_server.sites import SiteError, SiteNotFound
from fms_server.task import JobError, JobNotFound

router = APIRouter(prefix="/api/v1", tags=["missions"])

OPEN_STATUSES = ("PENDING", "IN_PROGRESS", "ON_HOLD")
STATUSES = ("PENDING", "IN_PROGRESS", "ON_HOLD", "COMPLETED", "FAILED", "CANCELED")
TYPES = ("SUPPLY", "RETRIEVE", "RETURN", "EXCHANGE")
ETA_SAMPLE = 50          # 예상 완료: 이 현장의 최근 성공 작업 수행 시간 평균 × 남은 작업 수
ETA_DEFAULT_JOB_S = 90.0 # 성공 기록이 없을 때 작업 하나에 잡는 시간 (초)


class CreateMissionRequest(BaseModel):
    mission_type: str
    station: str = Field(min_length=1)
    item_code: Optional[str] = None
    priority: StrictInt = 3
    due_at: Optional[datetime] = None


def _planner(request: Request):
    return request.app.state.missions


def _check_site(request: Request, site_id: str) -> None:
    try:
        request.app.state.sites.location_store(site_id)
    except SiteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except SiteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _epoch(value: Optional[datetime]) -> Optional[float]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)   # 시간대 없는 값은 UTC 로 본다
    return value.timestamp()


def _retries(jobs, site_id: str) -> dict:
    """retry_of → 그 작업의 재시도 작업들. 요청마다 작업 목록을 한 번만 읽는다."""
    out: dict = {}
    for j in jobs.list(site_id):
        if j.retry_of:
            out.setdefault(j.retry_of, []).append(j)
    return out


def _job_out(jobs, retries: dict, link: dict) -> dict:
    """미션 작업 한 자리: 재시도했으면 마지막 재시도 작업의 상태를 보인다."""
    out = {"job_id": link["job_id"], "seq": link["seq"], "container_id": link["container_id"],
           "from": None, "to": None, "status": None, "depends_on": [], "retried_as": None}
    try:
        job = jobs.get(link["job_id"])
    except JobNotFound:
        return out
    for command in job.commands:
        if command.kind == "pickup" and out["from"] is None:
            out["from"] = command.target
        elif command.kind == "drop":
            out["to"] = command.target
    out["depends_on"] = list(job.depends_on)
    current = job
    for _ in range(20):   # 재시도 사슬 상한 (missions._latest 와 같다)
        later = retries.get(current.job_id)
        if not later:
            break
        current = max(later, key=lambda j: (j.created_at, j.job_id))
    out["status"] = current.status.value
    if current.job_id != job.job_id:
        out["retried_as"] = current.job_id
    return out


def _avg_job_seconds(jobs, site_id: str) -> float:
    """최근 성공 작업(배정→끝)의 평균 수행 시간. 예상 완료 계산용 근사 (추정값)."""
    done = sorted((j for j in jobs.list(site_id) if j.status.value == "success" and j.dispatched_at),
                  key=lambda j: j.updated_at, reverse=True)[:ETA_SAMPLE]
    spans = []
    for j in done:
        try:
            spans.append(datetime.fromisoformat(j.updated_at).timestamp() - datetime.fromisoformat(j.dispatched_at).timestamp())
        except ValueError:
            continue
    spans = [x for x in spans if x > 0]
    return sum(spans) / len(spans) if spans else ETA_DEFAULT_JOB_S


def _eta(out: dict, avg_s: float) -> tuple[Optional[str], Optional[float]]:
    """(예상 완료 ISO, 납기 여유 초). 끝난 미션은 끝난 시각, 여유는 납기가 있을 때만."""
    if out["status"] in ("COMPLETED", "FAILED", "CANCELED"):
        return out["finished_at"], None
    remaining = max(out["jobs_total"] - out["jobs_done"], 1 if out["status"] == "PENDING" else 0)
    eta = datetime.now(timezone.utc).timestamp() + remaining * avg_s
    slack = None
    if out["due_at"]:
        slack = round(datetime.fromisoformat(out["due_at"]).timestamp() - eta, 1)
    return datetime.fromtimestamp(eta, timezone.utc).isoformat(), slack


def _mission_out(request: Request, mission: dict, *, detail: bool, retries: Optional[dict] = None) -> dict:
    jobs = request.app.state.jobs
    links = mission.get("jobs") or []
    if retries is None:
        retries = _retries(jobs, mission["site_id"])
    job_rows = [_job_out(jobs, retries, link) for link in links]
    out = {
        "mission_id": mission["mission_id"],
        "site_id": mission["site_id"],
        "map_id": mission["map_id"],
        "mission_type": mission["mission_type"],
        "item_code": mission.get("item_code"),
        "station": mission["station_location_id"],
        "priority": mission["priority"],
        "due_at": iso(mission["due_at"]) if mission["due_at"] is not None else None,
        "status": mission["status"],
        "pending_reason": mission["pending_reason"],
        "created_at": iso(mission["created_at"]),
        "started_at": iso(mission["started_at"]) if mission["started_at"] is not None else None,
        "finished_at": iso(mission["finished_at"]) if mission["finished_at"] is not None else None,
        "jobs_done": sum(1 for j in job_rows if j["status"] == "success"),
        "jobs_total": len(job_rows),
        "code": f"M-{mission['mission_id']:04d}",
        "run_id": mission["run_id"],
    }
    if detail:
        out["jobs"] = job_rows
        out["picks"] = mission.get("picks")
        out["requested_by"] = mission["requested_by"]
    return out


@router.get("/sites/{site_id}/missions")
def list_missions(request: Request, site_id: str, page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
                  status: Optional[str] = None, mission_type: Optional[str] = None, station: Optional[str] = None,
                  run_id: Optional[str] = None, from_: Optional[datetime] = Query(None, alias="from"),
                  to: Optional[datetime] = None):
    """API-160 미션 목록 (FR-U-09). 최근 것부터. status 는 쉼표로 여럿 줄 수 있다 (예: PENDING,ON_HOLD)."""
    _check_site(request, site_id)
    where, args = ["site_id = ?"], [site_id]
    if status:
        wanted = [x.strip().upper() for x in status.split(",") if x.strip()]
        if any(x not in STATUSES for x in wanted):
            raise HTTPException(status_code=422, detail=f"status 는 {', '.join(STATUSES)} 중 하나")
        where.append(f"status IN ({','.join('?' * len(wanted))})")
        args += wanted
    if mission_type:
        if mission_type.upper() not in TYPES:
            raise HTTPException(status_code=422, detail=f"mission_type 은 {', '.join(TYPES)} 중 하나")
        where.append("mission_type = ?")
        args.append(mission_type.upper())
    for column, value in (("station_location_id", station), ("run_id", run_id)):
        if value:
            where.append(f"{column} = ?")
            args.append(value)
    if from_ is not None:
        where.append("created_at >= ?")
        args.append(_epoch(from_))
    if to is not None:
        where.append("created_at < ?")
        args.append(_epoch(to))
    db = request.app.state.db
    clause = " AND ".join(where)
    total = db.query(f"SELECT COUNT(*) FROM mission WHERE {clause}", tuple(args))[0][0]
    ids = [r[0] for r in db.query(f"SELECT mission_id FROM mission WHERE {clause} ORDER BY mission_id DESC"
                                  " LIMIT ? OFFSET ?", (*args, size, (page - 1) * size))]
    jobs = request.app.state.jobs
    retries, avg_s = _retries(jobs, site_id), _avg_job_seconds(jobs, site_id)
    items = []
    for mission_id in ids:
        out = _mission_out(request, _planner(request).get(mission_id), detail=False, retries=retries)
        out["eta"], slack = _eta(out, avg_s)
        out["due_risk"] = slack is not None and slack < 0
        items.append(out)
    return {"items": items, "page": page, "size": size, "total": total}


@router.get("/sites/{site_id}/missions/{mission_id}")
def get_mission(request: Request, site_id: str, mission_id: int):
    """API-162 미션 상세 (FR-U-19): 하위 작업·상태·선행, 선택 근거(picks), 예상 완료·납기 여유."""
    _check_site(request, site_id)
    try:
        mission = _planner(request).get(mission_id)
    except MissionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    if mission["site_id"] != site_id:
        raise HTTPException(status_code=404, detail=f"미션 {mission_id} 없음")
    out = _mission_out(request, mission, detail=True)
    out["eta"], out["due_slack_s"] = _eta(out, _avg_job_seconds(request.app.state.jobs, site_id))
    return out


# Idempotency-Key 헤더 -> (만료 시각, 본문 해시, mission_id). 더블 클릭·재시도로 같은 미션이 여러 번 생기지 않게 (QA D-22).
# 프로세스 메모리에만 둔다 (재시작하면 잊는다). 같은 키의 동시 요청은 _IDEMPOTENCY_LOCK 으로 줄 세운다.
_IDEMPOTENCY: dict[tuple, tuple[float, str, int]] = {}
_IDEMPOTENCY_LOCK = threading.Lock()
IDEMPOTENCY_TTL_S = 600.0


@router.post("/sites/{site_id}/missions", status_code=201)
def create_mission(request: Request, site_id: str, body: CreateMissionRequest):
    _check_site(request, site_id)
    identity = resolve_identity(request) or {}
    key = (request.headers.get("Idempotency-Key") or "").strip()[:128]
    if not key:
        return _create_mission(request, site_id, body, identity)
    digest = hashlib.sha256(json.dumps(body.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    slot = (id(request.app), site_id, identity.get("user_id"), key)
    with _IDEMPOTENCY_LOCK:
        now = time.monotonic()
        for k in [k for k, v in _IDEMPOTENCY.items() if v[0] < now]:
            del _IDEMPOTENCY[k]
        hit = _IDEMPOTENCY.get(slot)
        if hit is not None:
            if hit[1] != digest:
                raise HTTPException(status_code=409, detail="같은 Idempotency-Key 로 다른 내용의 미션을 요청했다")
            mission = _planner(request).get(hit[2])
            return _mission_out(request, mission, detail=True)
        out = _create_mission(request, site_id, body, identity)
        _IDEMPOTENCY[slot] = (now + IDEMPOTENCY_TTL_S, digest, out["mission_id"])
        return out


def _create_mission(request: Request, site_id: str, body: CreateMissionRequest, identity: dict):
    try:
        result = _planner(request).create(
            site_id, body.mission_type, body.station, item_code=body.item_code, priority=body.priority,
            due_at=_epoch(body.due_at), requested_by=identity.get("user_id"))
    except MissionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (MissionError, JobError) as exc:   # JobError: 작업 생성 실패 (잠금은 planner 가 풀었다)
        raise HTTPException(status_code=422, detail=str(exc)) from None
    mission = _planner(request).get(result["mission"]["mission_id"])
    out = _mission_out(request, mission, detail=True)
    out["inbound_count"] = request.app.state.db.query(
        "SELECT COUNT(*) FROM mission WHERE site_id = ? AND station_location_id = ? AND status IN (?, ?, ?)",
        (site_id, mission["station_location_id"], *OPEN_STATUSES))[0][0]
    return out


@router.post("/sites/{site_id}/missions/preview")
def preview_mission(request: Request, site_id: str, body: CreateMissionRequest):
    """API-164: 요청과 같은 본문으로 고를 컨테이너·슬롯과 작업 순서를 보인다. 잠그거나 저장하지 않는다."""
    _check_site(request, site_id)
    try:
        return _planner(request).preview(site_id, body.mission_type, body.station, item_code=body.item_code,
                                         priority=body.priority, due_at=_epoch(body.due_at))
    except MissionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except MissionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.post("/sites/{site_id}/missions/{mission_id}/cancel")
def cancel_mission(request: Request, site_id: str, mission_id: int):
    _check_site(request, site_id)
    planner = _planner(request)
    try:
        if planner.get(mission_id)["site_id"] != site_id:
            raise MissionNotFound(f"미션 {mission_id} 없음")
        identity = resolve_identity(request) or {}
        return planner.cancel(mission_id, actor=identity.get("name"))
    except MissionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except MissionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except MissionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
