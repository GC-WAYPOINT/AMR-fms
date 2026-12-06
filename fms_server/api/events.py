"""이벤트 이력 조회.

    GET /api/v1/events?site=&robot=&job=&kind=&severity=&since=&until=&after_id=&limit=

`kind` 는 쉼표로 여러 개, `job.` 처럼 점으로 끝나면 접두어. `since`/`until` 은 unix 초.
기록은 각 구성요소가 `EventLog.record` 로 한다 (`../events.py`).
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(prefix="/api/v1", tags=["events"])


def actor_of(request: Request) -> str:
    """운영자 조작의 주체. 인증이 켜져 있으면 API 키 이름, 아니면 요청 헤더 `X-FMS-Actor` 또는 'operator'."""
    key = getattr(request.state, "api_key", None)
    if key:
        return key["name"]
    return request.headers.get("X-FMS-Actor") or "operator"


def record(request: Request, kind: str, **fields) -> None:
    """API 계층의 운영자 조작 기록. 이벤트 로그가 없으면(구형 테스트) 아무것도 안 한다."""
    events = getattr(request.app.state, "events", None)
    if events is not None:
        fields.setdefault("actor", actor_of(request))
        events.record(kind, **fields)


EXPORT_MAX_ROWS = 100_000   # API-121: 넘으면 422 (ERR-2009, MSG-121 "조건을 좁혀 주세요")
CSV_COLUMNS = ("id", "time", "site_id", "kind", "severity", "robot_id", "job_id", "actor", "data")


@router.get("/events/export")
def export_events(request: Request, site: str | None = None, robot: str | None = None,
                  job: str | None = None, kind: str | None = None, severity: str | None = None,
                  since: float | None = None, until: float | None = None):
    """API-121 이벤트 CSV 내보내기 (FR-A-21, 관리자). 필터는 API-120 과 같다. 오래된 것부터, 최대 10만 행.

    엑셀에서 한글이 깨지지 않게 UTF-8 BOM 을 붙인다. time 은 ISO 8601 UTC, data 는 JSON 문자열.
    """
    import csv
    import io
    from datetime import datetime, timezone

    from fastapi.responses import StreamingResponse

    rows = request.app.state.events.query(site=site, robot=robot, job=job, kind=kind, severity=severity,
                                          since=since, until=until, limit=EXPORT_MAX_ROWS + 1, ascending=True)
    if len(rows) > EXPORT_MAX_ROWS:
        raise HTTPException(422, f"내보낼 행이 {EXPORT_MAX_ROWS:,}개를 넘는다. 기간·유형 조건을 좁혀 주세요 (ERR-2009)")

    def generate():
        buf = io.StringIO()
        writer = csv.writer(buf)
        buf.write("\ufeff")
        writer.writerow(CSV_COLUMNS)
        for i, e in enumerate(rows):
            writer.writerow([e["id"], datetime.fromtimestamp(e["ts"], timezone.utc).isoformat(), e["site_id"] or "",
                             e["kind"], e["severity"], e["robot_id"] or "", e["job_id"] or "", e["actor"] or "",
                             json.dumps(e["data"], ensure_ascii=False) if e["data"] else ""])
            if i % 1000 == 999:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    name = f"events-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.csv"
    return StreamingResponse(generate(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/events")
def list_events(request: Request, site: str | None = None, robot: str | None = None,
                job: str | None = None, kind: str | None = None, severity: str | None = None,
                since: float | None = None, until: float | None = None, after_id: int | None = None,
                limit: int = Query(default=200, ge=1, le=5000)):
    events = request.app.state.events
    rows = events.query(site=site, robot=robot, job=job, kind=kind, severity=severity,
                        since=since, until=until, after_id=after_id, limit=limit)
    return {"events": rows, "count": len(rows)}
