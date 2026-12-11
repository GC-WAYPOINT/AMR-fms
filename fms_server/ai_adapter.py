"""AI 추론과 규칙 기반 안전 대체의 공통 경계."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import math
import threading
import time
from typing import Any, Callable, Mapping, Protocol

log = logging.getLogger("fms.ai")

from ai.modeling import (
    ANOMALY_FEATURES, ANOMALY_WINDOW_FEATURES, ANOMALY_WINDOWS,
    BATTERY_FEATURES, CONGESTION_FEATURES,
)


class Predictor(Protocol):
    def __call__(self, features: Mapping[str, Any]) -> float: ...


@dataclass(frozen=True)
class Prediction:
    value: float
    source: str
    model: str | None
    ms: float


@dataclass(frozen=True)
class AnomalyResult:
    score: float
    reasons: tuple[tuple[str, float], ...]
    source: str
    model: str | None
    ms: float


@dataclass(frozen=True)
class _Model:
    name: str
    predict: Predictor


class AIAdapter:
    """모델 오류가 FMS 오류로 번지지 않도록 규칙값을 항상 보장한다."""

    def __init__(
        self,
        *,
        timeout_ms: float = 100.0,
        breaker_seconds: float = 60.0,
        breaker_after: int = 1,
        events=None,
        clock: Callable[[], float] = time.time,
        timer: Callable[[], float] = time.perf_counter,
    ) -> None:
        if timeout_ms <= 0:
            raise ValueError("AI 추론 제한 시간은 0보다 커야 합니다")
        self.timeout_ms = float(timeout_ms)
        self.breaker_seconds = float(breaker_seconds)
        # breaker_seconds 안에 제한 시간 초과가 이만큼 쌓이면 연다. 부하가 큰 순간 한 번 튄 지연으로 60 초씩 AI 가
        # 꺼져 cleanroom2 AI 비교 회차의 70% 가 규칙값으로 돌았다
        self.breaker_after = max(1, int(breaker_after))
        self._timeouts: dict[str, list[float]] = {}
        self._events = events
        self._clock = clock
        self._timer = timer
        self._models: dict[str, _Model] = {}
        self._loaded: dict[str, Any] = {}
        self._breaker_until: dict[str, float] = {}
        self._last_fallback_event: dict[tuple[str, str], float] = {}
        self._calls = 0
        self._fallbacks = 0
        self._total_ms = 0.0
        self._lock = threading.RLock()

    def set_model(self, kind: str, predictor: Predictor, *, name: str) -> None:
        with self._lock:
            self._models[kind] = _Model(name, predictor)
            self._breaker_until.pop(kind, None)

    def reload(self, registry) -> Mapping[str, Any]:
        """활성·채택 모델만 원자적으로 읽고 특징 계약을 검증한다."""

        expected = {
            "congestion": CONGESTION_FEATURES,
            "battery": BATTERY_FEATURES,
            "anomaly": ANOMALY_FEATURES,
        }
        staged: dict[str, tuple[_Model, Any]] = {}
        failed: list[dict] = []
        for card in registry.list():
            if not card.get("active") or not card.get("accepted"):
                continue
            kind = str(card["kind"])
            if list(card.get("features", [])) != expected[kind]:
                raise ValueError(f"{card['id']} 특징 순서가 FMS 계약과 다릅니다")
            import joblib

            try:
                model = joblib.load(f"{card['path']}/model.joblib")
            except Exception as exc:   # 손상·삭제된 모델 파일: 그 모델만 빼고 규칙값으로 (QA D-06, FR-S-15)
                log.warning("AI 모델 %s 적재 실패 — 규칙값으로 대체: %r", card.get("id"), exc)
                failed.append({"id": str(card.get("id")), "kind": kind, "error": repr(exc)[:200]})
                continue
            if kind == "anomaly":
                predictor = lambda features, value=model: value.score([features["__vector__"]])[0]
            else:
                predictor = lambda features, value=model: value.predict_one(features)
            slot = f"congestion:{card.get('map_id')}" if kind == "congestion" else kind
            staged[slot] = (_Model(str(card["id"]), predictor), model)
        with self._lock:
            self._models = {kind: value[0] for kind, value in staged.items()}
            self._loaded = {kind: value[1] for kind, value in staged.items()}
            self._breaker_until.clear()
            self._load_failures = failed
        return self.status()

    def clear_model(self, kind: str) -> None:
        with self._lock:
            self._models.pop(kind, None)
            self._loaded.pop(kind, None)
            self._breaker_until.pop(kind, None)

    def has_model(self, kind: str) -> bool:
        """그 종류(예: "battery", "congestion:<map_id>")의 활성 모델이 실려 있나."""
        with self._lock:
            return kind in self._models

    def predict_wait(self, features: Mapping[str, Any]) -> Prediction:
        rule = (
            (float(features.get("queue_len", 0)) + float(features.get("reserved_ahead", 0)))
            * float(features.get("avg_pass_s", 0))
        )
        slot = f"congestion:{features.get('map_id')}"
        return self.predict(slot, features, rule_value=max(0.0, rule))

    def predict_soc_after(self, features: Mapping[str, Any]) -> Prediction:
        rule = (
            float(features.get("soc_now", 0))
            - float(features.get("plan_dist_m", 0)) * float(features.get("rule_drain_per_m", 0.02))
            - (float(features.get("action_s", 0)) + float(features.get("exp_wait_s", 0)))
            * float(features.get("rule_idle_per_s", 0.002))
        )
        result = self.predict("battery", features, rule_value=max(0.0, min(100.0, rule)))
        return Prediction(max(0.0, min(100.0, result.value)), result.source, result.model, result.ms)

    def anomaly_score(self, windows: list[Mapping[str, Any]]) -> AnomalyResult:
        if not windows:
            raise ValueError("이상 탐지 창이 비어 있습니다")
        selected = windows[-ANOMALY_WINDOWS:]
        stall = any(
            float(row.get("released_ahead", 0)) > 0 and float(row.get("disp_m", 0)) < 0.3
            for row in selected
        )
        if len(selected) < ANOMALY_WINDOWS:
            return AnomalyResult(float(stall), (("stall_rule", float(stall)),), "rule", None, 0.0)
        vector = [float(row[name]) for row in selected for name in ANOMALY_WINDOW_FEATURES]
        prediction = self.predict("anomaly", {"__vector__": vector}, rule_value=float(stall))
        reasons: tuple[tuple[str, float], ...]
        with self._lock:
            model = self._loaded.get("anomaly")
        if prediction.source == "ai" and model is not None and hasattr(model, "reasons"):
            reasons = tuple(model.reasons(vector, limit=3))
        else:
            reasons = (("stall_rule", float(stall)),)
        return AnomalyResult(
            prediction.value, reasons, prediction.source, prediction.model, prediction.ms,
        )

    def predict(
        self,
        kind: str,
        features: Mapping[str, Any],
        *,
        rule_value: float,
    ) -> Prediction:
        """동기 추론하고 실패하면 유한한 규칙값을 반환한다."""

        rule = float(rule_value)
        if not math.isfinite(rule):
            raise ValueError("규칙 대체값은 유한한 수여야 합니다")
        now = self._clock()
        with self._lock:
            self._calls += 1
            model = self._models.get(kind)
            breaker_until = self._breaker_until.get(kind, 0.0)
        if breaker_until > now:
            return self._fallback(kind, "timeout", rule, 0.0, now)
        if model is None:
            return self._fallback(kind, "no_model", rule, 0.0, now)

        started = self._timer()
        try:
            value = float(model.predict(features))
        except Exception:
            elapsed_ms = max(0.0, (self._timer() - started) * 1000.0)
            return self._fallback(kind, "error", rule, elapsed_ms, now)
        elapsed_ms = max(0.0, (self._timer() - started) * 1000.0)
        if elapsed_ms > self.timeout_ms:
            with self._lock:
                recent = [t for t in self._timeouts.get(kind, []) if t > now - self.breaker_seconds] + [now]
                self._timeouts[kind] = recent
                if len(recent) >= self.breaker_after:
                    self._breaker_until[kind] = now + self.breaker_seconds
                    self._timeouts[kind] = []
            return self._fallback(kind, "timeout", rule, elapsed_ms, now)
        if not math.isfinite(value):
            return self._fallback(kind, "nan", rule, elapsed_ms, now)

        with self._lock:
            self._total_ms += elapsed_ms
        return Prediction(value=value, source="ai", model=model.name, ms=elapsed_ms)

    def _fallback(self, kind: str, reason: str, rule: float, ms: float, now: float) -> Prediction:
        with self._lock:
            self._fallbacks += 1
            self._total_ms += ms
            key = (kind, reason)
            last = self._last_fallback_event.get(key)
            should_record = last is None or now - last >= 60.0
            if should_record:
                self._last_fallback_event[key] = now
        if should_record and self._events is not None:
            self._events.record(
                "ai.fallback", severity="warning", kind=kind, reason=reason, ms=round(ms, 3),
            )
        return Prediction(value=rule, source="rule", model=None, ms=ms)

    def status(self) -> Mapping[str, Any]:
        now = self._clock()
        with self._lock:
            models = []
            for slot, model in sorted(self._models.items()):
                kind, separator, map_id = slot.partition(":")
                models.append({
                    "kind": kind, "map_id": map_id if separator else None, "name": model.name,
                })
            return {
                "models": models,
                "calls": self._calls,
                "fallbacks": self._fallbacks,
                "avg_ms": self._total_ms / self._calls if self._calls else 0.0,
                "breaker_open": sorted(kind for kind, until in self._breaker_until.items() if until > now),
                "load_failures": list(getattr(self, "_load_failures", [])),
            }
