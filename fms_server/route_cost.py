"""Expected-wait cost shared by robot assignment and route selection.

The policy only changes ranking costs.  Traffic admission and lease release
remain rule based in :mod:`fms_server.traffic`.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping


ROUTE_POLICIES = frozenset({"distance", "rule", "ai"})
V_AVG_MPS = 0.6


@dataclass(frozen=True)
class ExpectedWait:
    seconds: float
    source: str
    model: str | None = None


class RouteCostPolicy:
    """Convert a zone wait prediction into the distance-equivalent cost."""

    def __init__(self, mode: str = "distance", *, ai=None, v_avg: float = V_AVG_MPS) -> None:
        if mode not in ROUTE_POLICIES:
            raise ValueError(f"알 수 없는 경로 정책: {mode}")
        if not math.isfinite(v_avg) or v_avg <= 0:
            raise ValueError("평균 주행 속도는 0보다 큰 유한값이어야 합니다")
        self.mode = mode
        self.ai = ai
        self.v_avg = float(v_avg)

    @staticmethod
    def rule_wait(features: Mapping[str, Any]) -> float:
        queue = float(features.get("queue_len", 0) or 0)
        reserved = float(features.get("reserved_ahead", 0) or 0)
        average = float(features.get("avg_pass_s", 0) or 0)
        value = (queue + reserved) * average
        return max(0.0, value) if math.isfinite(value) else 0.0

    @staticmethod
    def contended(features: Mapping[str, Any]) -> bool:
        return any(float(features.get(name, 0) or 0) > 0 for name in ("queue_len", "reserved_ahead", "occupied"))

    def expected_wait(self, features: Mapping[str, Any]) -> ExpectedWait:
        if self.mode == "distance":
            return ExpectedWait(0.0, "distance")
        rule = self.rule_wait(features)
        if self.mode == "rule" or self.ai is None:
            return ExpectedWait(rule, "rule")
        if not self.contended(features):
            # 기다리는 로봇·예약·점유가 하나도 없는 존은 학습 데이터 밖이다 (표본은 실제로 지나간 존뿐).
            # 그대로 예측하면 빈 문에도 수십 초가 붙어 경로가 엉뚱하게 돌고 탐색도 느려진다. 규칙값(0)을 쓴다.
            return ExpectedWait(rule, "rule")
        prediction = self.ai.predict_wait(features)
        seconds = float(prediction.value)
        if not math.isfinite(seconds):
            return ExpectedWait(rule, "rule")
        return ExpectedWait(max(0.0, seconds), prediction.source, prediction.model)

    def distance_cost(self, features: Mapping[str, Any]) -> tuple[float, ExpectedWait]:
        wait = self.expected_wait(features)
        return self.v_avg * wait.seconds, wait
