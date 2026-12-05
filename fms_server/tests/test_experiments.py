"""FR-A-18 실험 시나리오 — YAML 검증(줄 번호), 맵 확인, 저장·수정·삭제 API (API-130~133·139)."""
from __future__ import annotations

import hashlib

import pytest

from fms_server.appdb import AppDb
from fms_server.experiments import ScenarioError, validate_yaml
from fms_server.main import app
from fms_server.tests.test_presets_allocator import env  # noqa: F401  (fixture)

URL = "/api/v1/experiments/scenarios"

GOOD = """\
name: cond4-r10
map_id: hall
robots: 10
duration_sec: 900
warmup_sec: 60
seeds: [901, 902, 903]
allocator: COST
traffic_control: RESERVATION
ai: {congestion: true, battery: true}
inventory: inv-floor1-a.csv # FL-11
missions:
  arrival: poisson
  rate_per_hour: 60
  mix: {SUPPLY: 0.5, RETRIEVE: 0.25, RETURN: 0.15, EXCHANGE: 0.1}
  stations: [S1, S2, S3, S4, S5]
  priority_dist: [0.1, 0.2, 0.4, 0.2, 0.1]
  due_sec: [300, 900]
robot: {speed_noise_pct: 5, dynamic_obstacles: false, path_refine: false}
faults: []
"""


@pytest.fixture
def client(env, tmp_path):
    """테스트마다 새 fms.db (세션 공용 DB 에 이름이 남지 않게)."""
    c = env[0]
    old = app.state.db
    app.state.db = AppDb(tmp_path / "expdb")
    yield c
    app.state.db.close()
    app.state.db = old


def errors_of(text, registry=None):
    with pytest.raises(ScenarioError) as info:
        validate_yaml(text, registry)
    return info.value.errors


def test_good_yaml_resolves_map_by_name(env):
    registry = env[1]
    v = validate_yaml(GOOD, registry)
    assert (v.name, v.cond, v.robot_count, v.duration_sec, v.seeds) == ("cond4-r10", "4", 10, 900, [901, 902, 903])
    assert v.site_id == "hq" and v.map_id == "f1"                       # 표시 이름 hall → UUID(f1)
    assert validate_yaml(GOOD.replace("map_id: hall", "map_id: f1"), registry).map_id == "f1"


def test_errors_carry_line_numbers():
    bad = GOOD.replace("robots: 10", "robots: 0").replace("RESERVATION", "MAGIC") \
              .replace("RETURN: 0.15", "RETURN: 0.5").replace("seeds: [901, 902, 903]", "seeds: [901, 901]")
    errs = errors_of(bad)
    by_field = {e["field"]: e for e in errs}
    assert by_field["robots"]["line"] == 3 and "1~50" in by_field["robots"]["reason"]
    assert by_field["traffic_control"]["line"] == 8
    assert by_field["missions.mix"]["line"] == 14 and "합은 1" in by_field["missions.mix"]["reason"]
    assert by_field["seeds"]["line"] == 6
    assert str(ScenarioError(errs)).startswith("3번째 줄: ")              # MSG-111 형식


def test_syntax_unknown_keys_required_and_cond():
    assert errors_of("name: a\n  robots: [1,\n")[0]["reason"].startswith("YAML 문법 오류")
    errs = errors_of("name: cond1-x\nmap_id: hall\nrobots: 2\nduration_sec: 600\nseeds: [1]\nspeeed: 3\n")
    assert errs[0]["field"] == "speeed" and errs[0]["line"] == 6
    errs = errors_of("name: cond1-x\nrobots: 2\n")
    assert {e["reason"] for e in errs} >= {"map_id 가 필요하다", "duration_sec 가 필요하다", "seeds 가 필요하다"}
    errs = errors_of("name: demo\nmap_id: hall\nrobots: 2\nduration_sec: 600\nseeds: [1]\n")
    assert "cond 를 정해야" in errs[0]["reason"]
    v = validate_yaml("name: demo\ncond: data\nmap_id: hall\nrobots: 2\nduration_sec: 600\nseeds: 7\n")
    assert v.cond == "DATA" and v.seeds == [7]
    assert validate_yaml(GOOD.replace("cond4-r10", "tune-a")).cond == "TUNE"


def test_faults_and_ranges():
    text = GOOD.replace("faults: []", "faults:\n  - {at_sec: 120, robot: AMR-003, fault: STALL, duration_sec: 30}\n"
                                      "  - {at_sec: 5000, fault: TELEPORT}\n")
    errs = errors_of(text)
    assert {e["field"] for e in errs} == {"faults.1.at_sec", "faults.1.fault"}
    assert all(e["line"] == 21 for e in errs)                            # 두 번째 항목 줄
    errs = errors_of(GOOD.replace("warmup_sec: 60", "warmup_sec: 900"))
    assert errs[0]["field"] == "warmup_sec"


def test_map_must_exist(env):
    registry = env[1]
    errs = errors_of(GOOD.replace("map_id: hall", "map_id: nowhere"), registry)
    assert errs[0]["field"] == "map_id" and errs[0]["line"] == 2
    errs = errors_of("site_id: zz\n" + GOOD, registry)
    assert errs[0]["field"] == "site_id"


def test_crud_api(client):
    c = client
    r = c.post(URL + "/validate", json={"yaml": GOOD})
    assert r.status_code == 200 and r.json()["valid"] and r.json()["summary"]["map_id"] == "f1"
    assert r.json()["run_command"].startswith(".venv/bin/python experiments/runner.py run --scenario cond4-r10 --seed 901 --fms ")
    r = c.post(URL + "/validate", json={"yaml": GOOD.replace("robots: 10", "robots: 99")})
    assert r.status_code == 422 and r.json()["code"] == "ERR-2008"
    assert r.json()["detail"].startswith("3번째 줄:") and r.json()["errors"][0]["line"] == 3

    r = c.post(URL, json={"yaml": GOOD})
    assert r.status_code == 201
    item = r.json()
    sid = item["scenario_id"]
    assert item["yaml"] == GOOD and item["sha256"] == hashlib.sha256(GOOD.encode()).hexdigest()
    assert (item["name"], item["map_id"], item["cond"], item["robot_count"], item["seeds"]) == \
        ("cond4-r10", "f1", "4", 10, [901, 902, 903])
    assert c.post(URL, json={"yaml": GOOD}).json()["code"] == "ERR-3007"           # 이름 중복
    assert c.post(URL, json={"yaml": GOOD, "name": "other"}).status_code == 422     # 요청 name ≠ YAML name

    assert [s["scenario_id"] for s in c.get(URL).json()["items"]] == [sid]
    assert c.get(URL, params={"name": "cond4-r10"}).json()["items"][0]["scenario_id"] == sid
    assert c.get(URL, params={"name": "none"}).json()["items"] == []
    assert c.get(f"{URL}/{sid}").json()["name"] == "cond4-r10"
    r = c.get(f"{URL}/999")
    assert r.status_code == 404 and r.json()["code"] == "ERR-3008"

    changed = GOOD.replace("robots: 10", "robots: 20").replace("cond4-r10", "cond4-r20")
    r = c.put(f"{URL}/{sid}", json={"yaml": changed})
    assert r.status_code == 200 and r.json()["robot_count"] == 20 and r.json()["name"] == "cond4-r20"
    assert r.json()["sha256"] != item["sha256"]
    assert c.put(f"{URL}/{sid}", json={"yaml": "robots: [\n"}).status_code == 422
    assert c.put(f"{URL}/999", json={"yaml": GOOD}).status_code == 404
    other = c.post(URL, json={"yaml": GOOD}).json()["scenario_id"]                 # 옛 이름은 다시 쓸 수 있다
    r = c.put(f"{URL}/{other}", json={"yaml": changed})
    assert r.status_code == 409 and r.json()["code"] == "ERR-3007"

    # 실행 기록이 있으면 삭제 거부
    with app.state.db.transaction() as db:
        db.execute("INSERT INTO experiment_run(run_id, scenario_id, seed, status, host, commits) "
                   "VALUES ('r1', ?, 901, 'DONE', 'pc1', '{}')", (sid,))
    r = c.delete(f"{URL}/{sid}")
    assert r.status_code == 409 and r.json()["code"] == "ERR-4003"
    assert c.delete(f"{URL}/{other}").status_code == 204
    assert c.delete(f"{URL}/{other}").status_code == 404
    app.state.events.flush()
    kinds = [e["kind"] for e in app.state.events.query(kind="experiment.")]
    assert "experiment.scenario_saved" in kinds and "experiment.scenario_deleted" in kinds


def test_experiments_need_admin():
    from fms_server.auth import required_role
    assert required_role("GET", URL) == "admin"
    assert required_role("POST", URL + "/validate") == "admin"


def test_scenario_times_epoch_in_db_iso_in_api(client):
    """INF-01: experiment_scenario 시각은 epoch 초, API 는 ISO 8601 UTC. updated_at 은 트리거가 갱신."""
    c = client
    sid = c.post(URL, json={"yaml": GOOD}).json()["scenario_id"]
    item = c.put(f"{URL}/{sid}", json={"yaml": GOOD.replace("robots: 10", "robots: 11")}).json()
    assert item["created_at"].endswith("+00:00") and item["updated_at"].endswith("+00:00")
    row = app.state.db.query("SELECT created_at, updated_at FROM experiment_scenario WHERE scenario_id = ?", (sid,))[0]
    assert isinstance(row["created_at"], float) and isinstance(row["updated_at"], float)
    assert row["updated_at"] >= row["created_at"]
