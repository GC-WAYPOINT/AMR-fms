from types import SimpleNamespace

import pytest

from fms_server.route_cost import RouteCostPolicy


FEATURES = {"queue_len": 2, "reserved_ahead": 1, "avg_pass_s": 4}


class FakeAI:
    def __init__(self, value=7, source="ai"):
        self.value = value
        self.source = source

    def predict_wait(self, features):
        return SimpleNamespace(value=self.value, source=self.source, model="congestion/v1")


def test_distance_policy_ignores_wait():
    cost, wait = RouteCostPolicy("distance").distance_cost(FEATURES)
    assert cost == 0
    assert wait.seconds == 0 and wait.source == "distance"


def test_rule_policy_uses_queue_and_reserved_count():
    cost, wait = RouteCostPolicy("rule", v_avg=0.6).distance_cost(FEATURES)
    assert wait.seconds == 12 and wait.source == "rule"
    assert cost == pytest.approx(7.2)


def test_ai_policy_uses_prediction_and_keeps_fallback_source():
    cost, wait = RouteCostPolicy("ai", ai=FakeAI(), v_avg=0.6).distance_cost(FEATURES)
    assert wait.seconds == 7 and wait.source == "ai"
    assert cost == pytest.approx(4.2)

    _, fallback = RouteCostPolicy("ai", ai=FakeAI(12, "rule")).distance_cost(FEATURES)
    assert fallback.seconds == 12 and fallback.source == "rule"


def test_invalid_policy_is_rejected():
    with pytest.raises(ValueError):
        RouteCostPolicy("mystery")


def test_ai_policy_skips_zones_without_contention():
    # 기다리는 로봇·예약·점유가 없는 존은 학습 범위 밖이라 AI 예측을 쓰지 않고 규칙값(0)을 쓴다
    idle = {"queue_len": 0, "reserved_ahead": 0, "occupied": 0, "avg_pass_s": 9, "eta_to_wait_s": 120}
    cost, wait = RouteCostPolicy("ai", ai=FakeAI(80)).distance_cost(idle)
    assert cost == 0 and wait.seconds == 0 and wait.source == "rule"
    _, busy = RouteCostPolicy("ai", ai=FakeAI(80)).distance_cost({**idle, "occupied": 1})
    assert busy.seconds == 80 and busy.source == "ai"
