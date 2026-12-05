"""튜닝 seed의 실측 결과로 작업 배정 가중치를 추천·저장한다."""
from __future__ import annotations

import itertools
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence


DEFAULT_WEIGHTS = {"floor_penalty": 60.0, "battery_weight": 0.2, "wait_weight": 1.0}
DEFAULT_GRID = {
    "floor_penalty": [30.0, 60.0, 90.0],
    "battery_weight": [0.1, 0.2, 0.4],
    "wait_weight": [0.5, 1.0, 1.5],
}


class PolicyTuningError(ValueError):
    pass


def _finite(value: Any, name: str, *, minimum: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise PolicyTuningError(f"{name}은 숫자여야 합니다") from exc
    if not math.isfinite(result) or result < minimum:
        raise PolicyTuningError(f"{name}은 {minimum} 이상의 유한값이어야 합니다")
    return result


def candidate_score(candidate: Mapping[str, Any], weights: Mapping[str, float]) -> float:
    distance = _finite(candidate.get("distance_m"), "distance_m")
    floors = _finite(candidate.get("floors", 1), "floors", minimum=1.0)
    battery = _finite(candidate.get("battery"), "battery")
    wait = _finite(candidate.get("expected_wait_s", 0), "expected_wait_s")
    if battery > 100:
        raise PolicyTuningError("battery는 100 이하여야 합니다")
    return (distance
            + float(weights["floor_penalty"]) * max(0.0, floors - 1.0)
            + float(weights["battery_weight"]) * (100.0 - battery)
            + float(weights["wait_weight"]) * wait * 0.6)


class PolicyTuner:
    def __init__(self, data_root: str | Path) -> None:
        self.path = Path(data_root) / "ai_assignment_policy.json"
        self._sites = self._load()

    def _load(self) -> dict[str, dict[str, float]]:
        if not self.path.is_file():
            return {}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PolicyTuningError("ai_assignment_policy.json이 손상되었습니다") from exc
        return {str(site): self._validate(weights) for site, weights in value.get("sites", {}).items()}

    @staticmethod
    def _validate(weights: Mapping[str, Any]) -> dict[str, float]:
        unknown = set(weights) - set(DEFAULT_WEIGHTS)
        if unknown:
            raise PolicyTuningError(f"알 수 없는 가중치: {sorted(unknown)[0]}")
        return {name: _finite(weights.get(name, default), name)
                for name, default in DEFAULT_WEIGHTS.items()}

    def get(self, site_id: str) -> dict[str, float]:
        return dict(self._sites.get(site_id, DEFAULT_WEIGHTS))

    def apply(self, site_id: str, weights: Mapping[str, Any]) -> dict[str, float]:
        selected = self._validate(weights)
        self._sites[site_id] = selected
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"sites": self._sites}, ensure_ascii=False, indent=2,
                                        sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(self.path)
        return dict(selected)

    def tune(self, samples: Sequence[Mapping[str, Any]],
             grid: Mapping[str, Sequence[Any]] | None = None) -> dict[str, Any]:
        if not samples:
            raise PolicyTuningError("튜닝 sample이 비어 있습니다")
        values = dict(DEFAULT_GRID)
        if grid is not None:
            unknown = set(grid) - set(DEFAULT_WEIGHTS)
            if unknown:
                raise PolicyTuningError(f"알 수 없는 grid 가중치: {sorted(unknown)[0]}")
            values.update(grid)
        normalized_grid = {
            name: [_finite(item, f"grid.{name}") for item in entries]
            for name, entries in values.items()
        }
        if any(not entries for entries in normalized_grid.values()):
            raise PolicyTuningError("각 grid 가중치에는 후보가 하나 이상 필요합니다")

        prepared = []
        for index, sample in enumerate(samples):
            candidates = sample.get("candidates")
            if not isinstance(candidates, list) or len(candidates) < 2:
                raise PolicyTuningError(f"sample[{index}].candidates는 2개 이상이어야 합니다")
            rows = []
            for candidate in candidates:
                if not isinstance(candidate, Mapping) or not str(candidate.get("robot_id", "")).strip():
                    raise PolicyTuningError(f"sample[{index}] 후보 robot_id가 필요합니다")
                actual = _finite(candidate.get("actual_duration_s"), "actual_duration_s")
                rows.append((dict(candidate), actual))
            prepared.append(rows)

        def objective(weights: Mapping[str, float]) -> float:
            regret = 0.0
            for candidates in prepared:
                chosen, chosen_actual = min(
                    candidates,
                    key=lambda item: (candidate_score(item[0], weights), str(item[0]["robot_id"])),
                )
                regret += chosen_actual - min(actual for _, actual in candidates)
            return regret / len(prepared)

        baseline = objective(DEFAULT_WEIGHTS)
        scored = []
        for floor, battery, wait in itertools.product(
                normalized_grid["floor_penalty"], normalized_grid["battery_weight"],
                normalized_grid["wait_weight"]):
            weights = {"floor_penalty": floor, "battery_weight": battery, "wait_weight": wait}
            scored.append((objective(weights), weights))
        best_score, best = min(scored, key=lambda item: (
            item[0], item[1]["floor_penalty"], item[1]["battery_weight"], item[1]["wait_weight"]))
        return {
            "recommendation": best, "sample_count": len(prepared),
            "mean_regret_s": round(best_score, 6),
            "baseline_mean_regret_s": round(baseline, 6),
            "improvement_s": round(baseline - best_score, 6),
            "searched": len(scored),
        }
