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
