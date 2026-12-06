"""2단계 — 우선순위·예약 시각·마감, 비용 기반 로봇 선택, 로봇 그룹."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from fms_server.assign import _safe, eligible, rank_candidates
from fms_server.main import app
from fms_server.task import JobStatus
from fms_server.tests.test_presets_allocator import BASE, env, preset  # noqa: F401  (fixture)


def publish(c, p, **body):
    r = c.post(BASE + f"/presets/{p['preset_id']}/publish", json=body)
    assert r.status_code == 200, r.text
    return r.json()["job_id"]


def to(target):
    return [{"type": "move", "target": target}]


def test_nearest_robot_wins_not_lowest_id(env):
    c, registry, jobs, coord, mqtt, online = env
    online("AMR-001", x=9.0, y=9.0)      # a1(1,1) 에서 멀다
    online("AMR-002", x=1.5, y=1.5)
    job_id = publish(c, preset(c, to("a1")))
    coord.allocate_pending()
    assert jobs.get(job_id).robot_id == "AMR-002"


def test_low_battery_breaks_distance_tie_and_id_breaks_full_tie(env):
    c, registry, jobs, coord, mqtt, online = env
    online("AMR-001", x=2.0, y=2.0, battery=30.0)
    online("AMR-002", x=2.0, y=2.0, battery=90.0)
    job = jobs.get(publish(c, preset(c, to("a1"))))
    order, _ = rank_candidates(job, app.state.fleet.available_robots(), registry)
    assert order == ["AMR-002", "AMR-001"]
    online("AMR-001", x=2.0, y=2.0, battery=90.0)
    order, _ = rank_candidates(job, app.state.fleet.available_robots(), registry)
    assert order == ["AMR-001", "AMR-002"]


def test_priority_overtakes_older_job(env):
    c, _, jobs, coord, _, online = env
    p = preset(c, to("a1"))
    first = publish(c, p)
    urgent = publish(c, p, priority=10)
    online("AMR-001")
    coord.allocate_pending()
    assert jobs.get(urgent).status == JobStatus.ASSIGNED
    assert jobs.get(first).status == JobStatus.PENDING


def test_patch_priority_only_pending(env):
    c, _, jobs, coord, _, online = env
    p = preset(c, to("a1"))
    a, b = publish(c, p), publish(c, p)
    assert c.patch(BASE + f"/jobs/{b}", json={"priority": 3}).json()["priority"] == 3
    online("AMR-001")
    coord.allocate_pending()
    assert jobs.get(b).status == JobStatus.ASSIGNED
    assert c.patch(BASE + f"/jobs/{b}", json={"priority": 1}).status_code == 409
    assert c.patch(BASE + f"/jobs/{a}", json={"priority": 1000}).status_code == 422


def test_not_before_and_deadline(env):
    c, _, jobs, coord, _, online = env
    now = datetime.now(timezone.utc)
    p = preset(c, to("a1"))
    job_id = publish(c, p, not_before=(now + timedelta(hours=1)).isoformat(),
                     deadline=(now + timedelta(hours=2)).isoformat())
    online("AMR-001")
    coord.allocate_pending()
    assert jobs.get(job_id).status == JobStatus.PENDING and jobs.get(job_id).error == "예약 시각 전"
    # 마감을 넘겨도 실패 처리하지 않고 이벤트만 남긴다
    coord.allocate_pending(now=time.time() + 3 * 3600)
    job = jobs.get(job_id)
    assert job.status == JobStatus.ASSIGNED and job.deadline_missed
    assert len(app.state.events.query(kind="job.deadline_missed", job=job_id)) == 1
    assert c.post(BASE + f"/presets/{p['preset_id']}/publish", json={"deadline": "내일"}).status_code == 422


def test_robot_group_filters_candidates(env):
    c, registry, jobs, coord, _, online = env
    online("AMR-001", x=1.0, y=1.0)
    online("AMR-002", x=9.0, y=9.0)
    r = c.put(BASE + "/robots/AMR-002", json={"groups": ["cart"]})
    assert r.json()["assignment"]["groups"] == ["cart"]
    job_id = publish(c, preset(c, to("a1")), robot_group="cart")
    coord.allocate_pending()
    assert jobs.get(job_id).robot_id == "AMR-002"         # 더 멀어도 그룹 로봇만
    other = publish(c, preset(c, to("a2")), robot_group="tow")
    online("AMR-001", x=1.0, y=1.0)
    coord.allocate_pending()
    assert jobs.get(other).status == JobStatus.PENDING and "tow" in jobs.get(other).error


def test_external_order_is_idempotent(env):
    c, _, jobs, coord, _, online = env
    body = {"commands": to("a1"), "external_id": "WMS-77", "auto_assign": True, "priority": 2}
    first = c.post(BASE + "/jobs", json=body).json()
    again = c.post(BASE + "/jobs", json=body).json()
    assert first["job_id"] == again["job_id"] and first["external_id"] == "WMS-77"
    assert len(jobs.list("hq")) == 1
    online("AMR-001")
    coord.allocate_pending()
    assert jobs.get(first["job_id"]).status == JobStatus.ASSIGNED


def test_ai_predicted_post_job_charge_excludes_candidate(env):
    c, _, jobs, coord, _, online = env
    original_ai, original_battery = coord.ai, coord.battery

    class FakeAI:
        def predict_wait(self, features):
            return SimpleNamespace(value=0.0, source="rule", model=None, ms=0.0)

        def predict_soc_after(self, features):
            value = 5.0 if features["soc_now"] < 60 else 70.0
            return SimpleNamespace(value=value, source="ai", model="battery-test", ms=1.0)

    class Policy:
        @staticmethod
        def policy(site_id):
            return {"enabled": True, "min_job_charge": 20}

    try:
        coord.ai, coord.battery = FakeAI(), Policy()
        online("AMR-001", x=1.1, y=1.1, battery=50.0)
        online("AMR-002", x=8.0, y=8.0, battery=80.0)
        job_id = publish(c, preset(c, to("a1")))
        coord.allocate_pending()
        assert jobs.get(job_id).robot_id == "AMR-002"
    finally:
        coord.ai, coord.battery = original_ai, original_battery


def test_battery_remaining_uses_recent_observed_drain(env):
    c, _, _, coord, _, online = env
    online("AMR-001", battery=50.0)
    now = time.time()
    coord._battery_runtime_history["AMR-001"] = [(now - 60, 60.0, False)]

    response = c.get("/api/v1/ai/sites/hq/battery-remaining")

    assert response.status_code == 200, response.text
    robot = next(row for row in response.json()["robots"] if row["robot_id"] == "AMR-001")
    assert robot["drain_rate_pct_per_min"] == pytest.approx(10.0, abs=0.02)
    assert robot["remaining_drive_s"] == pytest.approx(
        max(0.0, 50.0 - robot["reserve_soc"]) / 10.0 * 60.0, abs=0.2)
    assert robot["source"] == "observed" and robot["status"] == "ready"


def _rank_objects(*, map_id="m1", goal_map="m1", x=1.0, y=2.0):
    job = SimpleNamespace(
        site_id="hq",
        robot_group=None,
        system=None,
        commands=[],
        resolved_steps=[{"map_id": goal_map, "pose": {"x": 10.0, "y": 5.0}}],
    )
    record = SimpleNamespace(
        robot_id="R-1",
        state=SimpleNamespace(
            pose=SimpleNamespace(x=x, y=y),
            battery=SimpleNamespace(charge=80.0),
        ),
        supports=lambda _actions: True,
    )
    assignment = SimpleNamespace(
        site_id="hq", in_service=True, groups=[], map_id=map_id,
    )
    registry = SimpleNamespace(
        assignment_for=lambda _robot_id: assignment,
        map_store=lambda _site_id: object(),
    )
    return job, record, assignment, registry


def test_eligible_reports_missing_assignment_and_policy_rejection():
    job, record, assignment, _ = _rank_objects()
    assert eligible(job, record, None) == "다른 현장 로봇"
    assignment.in_service = False
    assert eligible(job, record, assignment) == "점검 중인 로봇"
    assignment.in_service = True
    record.supports = lambda _actions: False
    assert "factsheet" in eligible(job, record, assignment)
    record.supports = lambda _actions: True
    record.state.battery.charge = 9.0
    assert "20% 미만" in eligible(
        job, record, assignment, {"enabled": True, "min_job_charge": 20},
    )


def test_rank_cross_map_uses_elevator_landing(monkeypatch):
    import fms_server.charger_pool as charger_pool
    import fms_server.route as route

    job, record, _, registry = _rank_objects(map_id="m1", goal_map="m2")
    stops = [SimpleNamespace(map_id="m1"), SimpleNamespace(map_id="m2")]
    elevator = SimpleNamespace(stops=stops)
    elevators = SimpleNamespace(
        list=lambda _site_id: [elevator],
        geometry=lambda _site_id, _stop: SimpleNamespace(outside=(2.0, 3.0, 0.0)),
    )
    calls = []
    monkeypatch.setattr(charger_pool, "map_model", lambda *_args: object())
    monkeypatch.setattr(route, "_find_hops", lambda *_args: [("m1", "m2")])
    monkeypatch.setattr(route, "path_distances", lambda _model, xy, _robots: calls.append(xy) or [4.0])

    ranked, reason = rank_candidates(
        job, [record], registry, elevators=elevators,
        weights={"floor_penalty": 12.0, "battery_weight": 0.0},
    )

    assert ranked == ["R-1"] and reason is None
    assert calls == [(2.0, 3.0)]


def test_rank_falls_back_when_map_load_fails_and_normalizes_nan(monkeypatch):
    import fms_server.charger_pool as charger_pool

    job, record, assignment, registry = _rank_objects(x=float("nan"))
    good = SimpleNamespace(
        robot_id="R-2",
        state=SimpleNamespace(
            pose=SimpleNamespace(x=9.0, y=5.0),
            battery=SimpleNamespace(charge=80.0),
        ),
        supports=lambda _actions: True,
    )
    assignments = {"R-1": assignment, "R-2": assignment}
    registry.assignment_for = lambda robot_id: assignments[robot_id]
    monkeypatch.setattr(charger_pool, "map_model", lambda *_args: (_ for _ in ()).throw(ValueError("bad map")))

    ranked, reason = rank_candidates(job, [record, good], registry)

    assert ranked == ["R-2", "R-1"] and reason is None


def test_ai_rejecting_every_candidate_returns_reason(monkeypatch):
    import fms_server.charger_pool as charger_pool

    job, record, _, registry = _rank_objects()
    monkeypatch.setattr(charger_pool, "map_model", lambda *_args: object())

    ranked, reason = rank_candidates(
        job, [record], registry,
        ai_cost=lambda _record, _assignment, _features: (0.0, "예측 배터리 부족"),
    )

    assert ranked == [] and reason == "예측 배터리 부족"
    assert _safe(lambda: (_ for _ in ()).throw(RuntimeError("boom"))) is None


def test_ai_candidate_cost_skips_traffic_probe_when_unused(env, monkeypatch):
    """거리 경로 정책·assign_wait 꺼짐·배터리 모델 없음이면 후보마다 교통 오더를 시험 준비하지 않는다 (큰 맵 배정 지연)."""
    from fms_server.ai_adapter import AIAdapter
    c, _, jobs, coord, _, online = env
    original = coord.ai
    calls = []
    real = coord.traffic.prepare
    monkeypatch.setattr(coord.traffic, "prepare", lambda *a, **k: calls.append(1) or real(*a, **k))
    try:
        coord.ai = AIAdapter(timeout_ms=50)
        online("AMR-001", x=1.1, y=1.1, battery=80.0)
        online("AMR-002", x=8.0, y=8.0, battery=80.0)
        job_id = publish(c, preset(c, to("a1")))
        coord.allocate_pending()
        assert jobs.get(job_id).robot_id is not None
        assert len(calls) == 1          # 배정(dispatch) 한 번뿐, 후보 시험 준비 없음
    finally:
        coord.ai = original
