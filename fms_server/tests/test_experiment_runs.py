"""FR-A-19 실험 실행 모니터 — 러너 등록·보고·중지 요청, 끝 상태·INVALID, 실행 지표 저장 (API-134~137)."""
from __future__ import annotations

from fms_server.tests.test_experiments import GOOD, URL, client  # noqa: F401  (fixture)
from fms_server.tests.test_presets_allocator import env  # noqa: F401  (fixture)

RUNS = "/api/v1/experiments/runs"


def _scenario(c):
    r = c.post(URL, json={"yaml": GOOD})
    assert r.status_code == 201, r.text
    return r.json()["scenario_id"]


def test_register_report_stop_and_finish(client):
    c = client
    sid = _scenario(c)
    assert c.post(RUNS, json={"scenario": "nope", "seed": 1, "host": "pc"}).status_code == 404
    r = c.post(RUNS, json={"scenario": "cond4-r10", "seed": 901, "host": "pc-a", "commits": {"fms": "abc"},
                           "run_id": "data-cond4-s901"})
    assert r.status_code == 201, r.text
    run = r.json()
    assert (run["run_id"], run["scenario_id"], run["scenario"], run["status"], run["progress"]) == \
        ("data-cond4-s901", sid, "cond4-r10", "RUNNING", 0.0)
    assert c.post(RUNS, json={"scenario_id": sid, "seed": 901, "host": "pc-a", "run_id": "data-cond4-s901"}).status_code == 409

    r = c.patch(RUNS + "/data-cond4-s901", json={"progress": 0.4, "cpu": 55.5, "live": {"completed": 3}})
    assert r.status_code == 200 and r.json()["progress"] == 0.4 and r.json()["cpu"] == 55.5
    assert r.json()["cpu_max"] == 55.5 and r.json()["live"] == {"completed": 3.0}
    assert c.patch(RUNS + "/data-cond4-s901", json={"progress": 2}).status_code == 422
    assert c.patch(RUNS + "/data-cond4-s901", json={"status": "INVALID"}).status_code == 422   # 러너는 DONE·FAILED 만

    r = c.post(RUNS + "/data-cond4-s901/stop")
    assert r.status_code == 200 and r.json()["status"] == "STOP_REQUESTED"
    assert c.post(RUNS + "/data-cond4-s901/stop").status_code == 409
    r = c.patch(RUNS + "/data-cond4-s901", json={"progress": 0.5, "cpu": 40})   # 러너는 응답으로 중지 요청을 본다
    assert r.json()["status"] == "STOP_REQUESTED" and r.json()["cpu_max"] == 55.5

    r = c.patch(RUNS + "/data-cond4-s901", json={"status": "DONE", "metrics": {"throughput_per_h": 42.5, "deadlocks": 0}})
    assert r.status_code == 200
    done = r.json()
    assert done["status"] == "DONE" and done["progress"] == 1.0 and done["finished_at"]
    assert done["metrics"] == {"throughput_per_h": 42.5, "deadlocks": 0.0}
    assert c.patch(RUNS + "/data-cond4-s901", json={"progress": 1}).status_code == 409          # 끝난 실행
    items = c.get(RUNS).json()["items"]
    assert [i["run_id"] for i in items] == ["data-cond4-s901"]
    assert c.get(RUNS, params={"status": "RUNNING"}).json()["items"] == []
    assert c.get(RUNS, params={"status": "WHAT"}).status_code == 422
    assert c.get(RUNS + "/missing").status_code == 404


def test_cpu_over_90_marks_invalid_and_running_blocks_policy_change(client):
    c = client
    _scenario(c)
    run = c.post(RUNS, json={"scenario": "cond4-r10", "seed": 902, "host": "pc-b"}).json()
    assert run["run_id"].endswith("-s902")
    # 실행 중에는 할당·트래픽 정책을 바꿀 수 없다 (설계서: 실험 조건 고정, StrategyConfig.experiment_running → 409)
    from fms_server.main import app
    from fms_server.strategy_config import StrategyConfig
    assert StrategyConfig(app.state.db).experiment_running()
    c.patch(RUNS + "/" + run["run_id"], json={"cpu": 95})
    r = c.patch(RUNS + "/" + run["run_id"], json={"status": "DONE"})
    assert r.json()["status"] == "INVALID"                                       # CPU 포화 실행은 비교에서 뺀다
    run2 = c.post(RUNS, json={"scenario": "cond4-r10", "seed": 903, "host": "pc-b"}).json()
    assert c.patch(RUNS + "/" + run2["run_id"], json={"status": "FAILED"}).json()["status"] == "FAILED"
