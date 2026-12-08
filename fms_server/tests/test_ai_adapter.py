"""AIS-26 AI 추론 실패 시 규칙값 대체."""
from __future__ import annotations

import math

import pytest
import joblib

from ai.model_card import create_model_card, save_model_card
from ai.modeling import CONGESTION_FEATURES, TabularRegressor
from fms_server.ai_adapter import AIAdapter
from fms_server.events import EventLog
from fms_server.model_registry import ModelRegistry


class ConstantEstimator:
    def predict(self, rows):
        return [7.0 for _ in rows]


def test_no_model_returns_rule_and_throttles_same_fallback_event(tmp_path):
    now = [100.0]
    events = EventLog(tmp_path, clock=lambda: now[0])
    adapter = AIAdapter(events=events, clock=lambda: now[0])

    first = adapter.predict("wait", {}, rule_value=12.5)
    second = adapter.predict("wait", {}, rule_value=13.0)
    events.flush()

    assert first.value == 12.5 and first.source == "rule" and first.model is None
    assert second.value == 13.0
    rows = events.query(kind="ai.fallback")
    assert len(rows) == 1
    assert rows[0]["data"] == {"kind": "wait", "reason": "no_model", "ms": 0.0}
    events.stop()


def test_model_value_is_used_and_status_counts_calls():
    adapter = AIAdapter()
    adapter.set_model("wait", lambda features: features["queue"] * 2, name="synth3-v1")

    result = adapter.predict("wait", {"queue": 3}, rule_value=20)

    assert result.value == 6 and result.source == "ai" and result.model == "synth3-v1"
    assert adapter.status()["calls"] == 1
    assert adapter.status()["fallbacks"] == 0


@pytest.mark.parametrize(
    ("predictor", "reason"),
    [
        (lambda _: math.nan, "nan"),
        (lambda _: (_ for _ in ()).throw(RuntimeError("broken")), "error"),
    ],
)
def test_nan_and_exception_return_rule(tmp_path, predictor, reason):
    events = EventLog(tmp_path)
    adapter = AIAdapter(events=events)
    adapter.set_model("battery", predictor, name="battery-v1")

    result = adapter.predict("battery", {}, rule_value=55)
    events.flush()

    assert result.value == 55 and result.source == "rule"
    assert events.query(kind="ai.fallback")[0]["data"]["reason"] == reason
    events.stop()


def test_timeout_opens_breaker_for_following_calls(tmp_path):
    now = [100.0]
    timer_values = iter((1.0, 1.2, 2.0, 2.001))
    called = []
    events = EventLog(tmp_path, clock=lambda: now[0])
    adapter = AIAdapter(
        timeout_ms=100,
        breaker_seconds=60,
        events=events,
        clock=lambda: now[0],
        timer=lambda: next(timer_values),
    )
    adapter.set_model("wait", lambda _: called.append(True) or 3.0, name="slow")

    first = adapter.predict("wait", {}, rule_value=10)
    second = adapter.predict("wait", {}, rule_value=11)
    now[0] = 161.0
    third = adapter.predict("wait", {}, rule_value=12)

    assert first.source == "rule" and first.ms == pytest.approx(200)
    assert second.value == 11 and len(called) == 2  # 세 번째 호출에서만 모델을 다시 부른다
    assert third.source == "ai"
    assert adapter.status()["breaker_open"] == []
    events.stop()


def test_rule_value_must_be_finite():
    with pytest.raises(ValueError, match="유한한 수"):
        AIAdapter().predict("wait", {}, rule_value=math.nan)


def test_domain_wrappers_calculate_safe_rule_values():
    adapter = AIAdapter()

    wait = adapter.predict_wait({"queue_len": 2, "reserved_ahead": 1, "avg_pass_s": 4})
    battery = adapter.predict_soc_after({"soc_now": 50, "plan_dist_m": 100, "action_s": 10, "exp_wait_s": 20})

    assert wait.value == 12 and wait.source == "rule"
    assert battery.value == pytest.approx(47.94) and battery.source == "rule"


def test_short_anomaly_window_uses_stall_rule():
    result = AIAdapter().anomaly_score([{"released_ahead": 2, "disp_m": 0.1}])

    assert result.score == 1.0 and result.source == "rule"
    assert result.reasons == (("stall_rule", 1.0),)


def test_reload_discovers_accepted_map_model_and_predicts(tmp_path):
    path = tmp_path / "congestion" / "map-v1"
    categories = {"zone_id": ["z1"], "direction": ["east"]}
    path.mkdir(parents=True)
    joblib.dump(
        TabularRegressor(ConstantEstimator(), CONGESTION_FEATURES, ["zone_id", "direction"], categories),
        path / "model.joblib",
    )
    card = create_model_card(
        name="map-v1", kind="congestion", map_id="map-1", version="v1",
        features=CONGESTION_FEATURES, metrics={"mae": 1}, dataset_version="v1",
        dataset_sha256="a" * 64, seeds={"train_seeds": [101], "val_seeds": [102]},
        params={}, commit="abc", accepted=True,
    )
    save_model_card(path / "model_card.json", card)
    registry = ModelRegistry(tmp_path)
    adapter = AIAdapter()

    status = adapter.reload(registry)
    result = adapter.predict_wait({
        "map_id": "map-1", "entries_1m": 0, "entries_3m": 0,
        "queue_len": 1, "queue_len_dir": 1, "reserved_ahead": 0,
        "avg_pass_s": 10, "occupied": 0, "occ_elapsed_s": 0,
        "eta_to_wait_s": 1, "order_density": 0, "moving_robots": 1,
        "floor_cap": 2, "zone_id": "z1", "direction": "east",
    })

    assert status["models"][0]["map_id"] == "map-1"
    assert result.value == 7 and result.source == "ai"


def test_breaker_after_needs_repeated_timeouts(tmp_path):
    now = [100.0]
    # 느림(200 ms), 빠름, 느림, 느림 -> 세 번째 초과에서 연다
    timer_values = iter((1.0, 1.2, 2.0, 2.001, 3.0, 3.2, 4.0, 4.2))
    adapter = AIAdapter(timeout_ms=100, breaker_seconds=60, breaker_after=3, clock=lambda: now[0],
                        timer=lambda: next(timer_values))
    adapter.set_model("wait", lambda _: 3.0, name="m")
    assert adapter.predict("wait", {}, rule_value=10).source == "rule"
    assert adapter.predict("wait", {}, rule_value=10).source == "ai"     # 한 번 튄 지연으로는 열리지 않는다
    adapter.predict("wait", {}, rule_value=10)
    assert adapter.status()["breaker_open"] == []
    adapter.predict("wait", {}, rule_value=10)
    assert adapter.status()["breaker_open"] == ["wait"]
