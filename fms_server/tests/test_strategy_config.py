"""운영 규칙 설정 (FR-A-23, 설계서 API-084·085 · strategy_config)."""
from __future__ import annotations

import pytest

from fms_server import task
from fms_server.appdb import AppDb
from fms_server.main import app
from fms_server.strategy_config import DEFAULTS, StrategyConfig, StrategyConfigError
from fms_server.task import JobStatus
from fms_server.tests.test_presets_allocator import BASE, env  # noqa: F401  (fixture)

URL = "/api/v1/sites/hq/config/dispatch"


def test_defaults_and_versioned_update(tmp_path):
    store = StrategyConfig(AppDb(tmp_path))
    first = store.dispatch("hq")
    assert first["on_predecessor_failed"] == "HOLD" and first["updated_at"] is None
    assert store.predecessor_policy("hq") is None   # 설정 전이면 모듈 기본값을 쓴다
    after = store.update_dispatch("hq", {"on_predecessor_failed": "CASCADE_CANCEL", "pending_retry_sec": 20}, None)
    assert after["on_predecessor_failed"] == "CASCADE_CANCEL" and after["pending_retry_sec"] == 20
    assert after["opt_period_sec"] == DEFAULTS["opt_period_sec"] and after["updated_at"] is not None
    store.update_dispatch("hq", {"preassign": False}, None)
    rows = store._db.query("SELECT is_active, on_predecessor_failed, preassign FROM strategy_config ORDER BY config_id")
    assert [tuple(r) for r in rows] == [(0, "CASCADE_CANCEL", 1), (1, "CASCADE_CANCEL", 0)]   # 이전 값 유지·이력
    assert store.dispatch("b2")["updated_at"] is None   # 현장별


@pytest.mark.parametrize("values", [
    {"on_predecessor_failed": "IGNORE"}, {"pending_retry_sec": 4}, {"pending_retry_sec": 10.5},
    {"opt_period_sec": 31}, {"preassign": 1}, {"reassign_max": True}, {"color": "red"}])
def test_invalid_values(tmp_path, values):
    store = StrategyConfig(AppDb(tmp_path))
    with pytest.raises(StrategyConfigError):
        store.update_dispatch("hq", values, None)
    assert store.dispatch("hq")["updated_at"] is None


def test_rest_and_policy_applies_to_dependencies(env):
    client, _, jobs, coord, _, _ = env
    assert client.get(URL).json()["on_predecessor_failed"] == "HOLD"
    assert client.put(URL, json={"pending_retry_sec": 2}).status_code == 422
    assert client.put(URL, json={"site_id": "b2", "pending_retry_sec": 20}).status_code == 422
    r = client.put(URL, json={"site_id": "hq", "on_predecessor_failed": "CASCADE_CANCEL"})
    assert r.status_code == 200, r.text
    assert r.json()["on_predecessor_failed"] == "CASCADE_CANCEL" and "allocator" not in r.json()
    assert client.get("/api/v1/sites/nope/config/dispatch").status_code == 404
    try:
        move = [{'type': 'move', 'target': 'a1'}]
        pre = client.post(BASE + '/jobs', json={'commands': move, 'auto_assign': True}).json()['job_id']
        after = client.post(BASE + '/jobs', json={'commands': move, 'auto_assign': True, 'depends_on': [pre]}).json()['job_id']
        with coord.lock:
            coord._finish(jobs.get(pre), JobStatus.FAILED, '시험')
        assert jobs.get(after).status == JobStatus.CANCELED   # 모듈 기본값(HOLD)이 아니라 현장 설정을 따른다
        assert task.DEPENDENCY_FAILURE_POLICY == task.DEPENDENCY_HOLD
    finally:   # 앱 DB 는 테스트끼리 공유된다 — 설정을 지워 다른 테스트가 모듈 기본값을 쓰게
        with app.state.db.transaction() as conn:
            conn.execute("DELETE FROM strategy_config WHERE site_id = 'hq'")
        app.state.strategy_config._cache.clear()


# -- 할당·트래픽 정책 (FR-A-12, API-080·081) ---------------------------------

SURL = "/api/v1/sites/hq/config/strategy"


def test_strategy_defaults_update_and_history(tmp_path):
    store = StrategyConfig(AppDb(tmp_path))
    first = store.strategy("hq")
    assert first["allocator"] == "GREEDY" and first["weights"]["due"] == 1.2 and first["updated_at"] is None
    store.update_dispatch("hq", {"pending_retry_sec": 20}, None)
    after = store.update_strategy("hq", {"allocator": "COST", "weights": {"due": 2.5}, "topk": 3,
                                         "use_ai_congestion": True}, None, source="TS-01")
    assert after["allocator"] == "COST" and after["weights"] == {"travel": 1.0, "wait": 0.5, "battery": 0.8,
                                                                "congestion": 0.6, "due": 2.5}
    assert after["topk"] == 3 and after["use_ai_congestion"] is True and after["source"] == "TS-01"
    assert store.dispatch("hq")["pending_retry_sec"] == 20            # 운영 규칙은 그대로
    store.update_dispatch("hq", {"reassign_max": 1}, None)
    assert store.strategy("hq")["source"] == "TS-01"                  # 규칙만 바꾸면 가중치 출처 유지
    alloc = store.allocation("hq")
    assert alloc["allocator"] == "COST" and alloc["weights"]["w_due"] == 2.5 and alloc["topk"] == 3
    assert store._db.query("SELECT COUNT(*) FROM strategy_config WHERE site_id = 'hq'")[0][0] == 3


@pytest.mark.parametrize("values", [
    {"allocator": "RANDOM"}, {"weights": {"due": 11}}, {"weights": {"speed": 1}}, {"weights": [1]},
    {"topk": 0}, {"topk": 2.5}, {"lookahead_nodes": 6}, {"safety_margin_sec": 4},
    {"traffic_control": "OFF"}, {"use_ai_congestion": 1}, {"on_predecessor_failed": "HOLD"}])
def test_strategy_invalid(tmp_path, values):
    store = StrategyConfig(AppDb(tmp_path))
    with pytest.raises(StrategyConfigError):
        store.update_strategy("hq", values, None)
    assert store.strategy("hq")["updated_at"] is None


def test_strategy_rest_applies_to_allocation_and_blocks_during_experiment(env, monkeypatch):
    client, _, jobs, coord, _, online = env
    store = app.state.strategy_config
    try:
        body = client.get(SURL).json()
        assert body["allocator"] == "GREEDY" and body["maps"] and all(
            m["traffic_control"] == "ZONE" for m in body["maps"].values())   # 맵별 실제 교통 방식
        assert client.put(SURL, json={"topk": 11}).status_code == 422
        assert client.put(SURL, json={"site_id": "b2", "allocator": "COST"}).status_code == 422
        r = client.put(SURL, json={"site_id": "hq", "allocator": "COST", "weights": {"battery": 0.0}})
        assert r.status_code == 200, r.text
        assert r.json()["allocator"] == "COST" and r.json()["weights"]["battery"] == 0.0
        # 실제 배정: 배터리 가중치 0 이면 가까운 AMR-001 (배터리 낮음)
        online('AMR-001', x=3.0, y=3.0, battery=30.0)
        online('AMR-002', x=8.0, y=8.0, battery=95.0)
        store._cache.clear()
        job = jobs.get(client.post(BASE + '/jobs', json={'commands': [{'type': 'move', 'target': 'a3'}],
                                                         'auto_assign': True}).json()['job_id'])
        coord.allocate_pending()
        assert job.robot_id == 'AMR-001'
        monkeypatch.setattr(store, "experiment_running", lambda: True)
        assert client.put(SURL, json={"allocator": "GREEDY"}).status_code == 409
        assert client.put(URL, json={"pending_retry_sec": 20}).status_code == 409
        assert client.get(SURL).json()["allocator"] == "COST"
        assert client.get("/api/v1/sites/nope/config/strategy").status_code == 404
    finally:
        with app.state.db.transaction() as conn:
            conn.execute("DELETE FROM strategy_config WHERE site_id = 'hq'")
        store._cache.clear()


def test_site_traffic_policy_is_default_for_maps_without_setting(env):
    """#37: 맵 교통 설정 > 현장 정책 > 기본값. RESERVATION 은 작업용 로드맵이 없는 맵에 적용하지 않는다."""
    client, _, _, coord, _, _ = env
    traffic = coord.traffic
    maps = [m.map_id for m in app.state.sites.map_store("hq").list_maps()]
    assert maps
    first = maps[0]
    try:
        r = client.put(SURL, json={"lookahead_nodes": 5, "safety_margin_sec": 1.5, "traffic_control": "RESERVATION"})
        assert r.status_code == 200, r.text
        opts = traffic.options("hq", first)
        assert (opts["lookahead_nodes"], opts["safety_margin_sec"]) == (5, 1.5)   # 맵 설정이 없으면 현장 정책
        assert opts["traffic_control"] == "ZONE"            # 작업용 로드맵이 없는 맵은 RESERVATION 을 받지 않는다
        traffic.set_options("hq", first, lookahead_nodes=2)
        assert traffic.options("hq", first)["lookahead_nodes"] == 2   # 맵 설정이 이긴다
        body = client.get(SURL).json()
        assert body["maps"][first]["lookahead_nodes"] == 2 and body["maps"][first]["safety_margin_sec"] == 1.5
    finally:
        traffic.data["options"].get(traffic.key("hq", first), {}).pop("lookahead_nodes", None)
        traffic.save()
        with app.state.db.transaction() as conn:
            conn.execute("DELETE FROM strategy_config WHERE site_id = 'hq'")
        app.state.strategy_config._cache.clear()
