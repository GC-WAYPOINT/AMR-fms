"""학습·평가·운영 추론에서 공유하는 특징 순서와 모델 래퍼."""
from __future__ import annotations

from dataclasses import dataclass
import csv
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


CONGESTION_FEATURES = [
    "entries_1m", "entries_3m", "queue_len", "queue_len_dir",
    "reserved_ahead", "avg_pass_s", "occupied", "occ_elapsed_s",
    "eta_to_wait_s", "order_density", "moving_robots", "floor_cap",
    "zone_id", "direction",
]
CONGESTION_CATEGORICAL = ["zone_id", "direction"]
BATTERY_FEATURES = [
    "soc_now", "plan_dist_m", "drain_rate_5m", "n_actions", "action_s",
    "zones_on_path", "exp_wait_s", "floors",
]
ANOMALY_WINDOW_FEATURES = [
    "v_mean", "v_cmd_ratio", "disp_m", "released_ahead", "waiting",
    "stop_s", "soc_slope", "pose_jump", "loc_score",
]
ANOMALY_WINDOWS = 6
ANOMALY_FEATURES = [
    f"{feature}_t-{offset}"
    for offset in reversed(range(ANOMALY_WINDOWS))
    for feature in ANOMALY_WINDOW_FEATURES
]


class ModelingError(ValueError):
    pass


def _number(value: Any, *, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ModelingError(f"{field} 값이 숫자가 아닙니다: {value!r}") from exc
    if not math.isfinite(result):
        raise ModelingError(f"{field} 값은 유한해야 합니다")
    return result


def read_records(data_dir: str | Path, kind: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """parquet을 우선하고, 작은 재현 시험용 JSONL·CSV도 읽는다."""

    directory = Path(data_dir)
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise ModelingError("manifest.json을 읽을 수 없습니다") from exc

    parquet = directory / f"{kind}.parquet"
    jsonl = directory / f"{kind}.jsonl"
    csv_path = directory / f"{kind}.csv"
    if parquet.exists():
        try:
            import pandas as pd
        except ImportError as exc:
            raise ModelingError("parquet을 읽으려면 ai/requirements.txt를 설치해야 합니다") from exc
        records = pd.read_parquet(parquet).to_dict(orient="records")
    elif jsonl.exists():
        records = []
        for number, line in enumerate(jsonl.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ModelingError(f"{jsonl.name}:{number} JSON이 올바르지 않습니다") from exc
            if not isinstance(value, dict):
                raise ModelingError(f"{jsonl.name}:{number} 행은 객체여야 합니다")
            records.append(value)
    elif csv_path.exists():
        with csv_path.open(encoding="utf-8", newline="") as stream:
            records = list(csv.DictReader(stream))
    else:
        raise ModelingError(f"{kind}.parquet/jsonl/csv 파일이 없습니다")
    if not records:
        raise ModelingError(f"{kind} 데이터가 비어 있습니다")
    return records, manifest


def split_records(records: Iterable[Mapping[str, Any]]) -> tuple[list[dict], list[dict]]:
    train = [dict(row) for row in records if str(row.get("split")) == "train"]
    validation = [dict(row) for row in records if str(row.get("split")) == "val"]
    if not train or not validation:
        raise ModelingError("train과 val split이 모두 필요합니다")
    train_runs = {str(row.get("run_id")) for row in train}
    validation_runs = {str(row.get("run_id")) for row in validation}
    overlap = sorted(train_runs & validation_runs)
    if overlap:
        raise ModelingError(f"train/val run_id가 겹칩니다: {overlap[0]}")
    return train, validation


def mean_absolute_error(actual: Sequence[float], predicted: Sequence[float]) -> float:
    if len(actual) != len(predicted) or not actual:
        raise ModelingError("MAE 입력 길이가 다르거나 비어 있습니다")
    return sum(abs(float(a) - float(p)) for a, p in zip(actual, predicted)) / len(actual)


def dataset_seeds(manifest: Mapping[str, Any]) -> dict[str, list[int]]:
    result = {"train_seeds": [], "val_seeds": []}
    for run in manifest.get("runs", []):
        split = str(run.get("split"))
        key = "train_seeds" if split == "train" else "val_seeds"
        seed = int(run["seed"])
        if seed not in result[key]:
            result[key].append(seed)
    for values in result.values():
        values.sort()
    return result


@dataclass
class TabularRegressor:
    """범주 사전을 모델과 함께 저장해 운영 입력 순서를 고정한다."""

    estimator: Any
    features: list[str]
    categorical: list[str]
    categories: dict[str, list[str]]
    clip_min: float | None = None
    clip_max: float | None = None

    @classmethod
    def fit_matrix(
        cls,
        rows: Sequence[Mapping[str, Any]],
        features: Sequence[str],
        categorical: Sequence[str],
    ) -> tuple[list[list[float]], dict[str, list[str]]]:
        categories = {
            name: sorted({str(row.get(name, "")) for row in rows})
            for name in categorical
        }
        model = cls(None, list(features), list(categorical), categories)
        return model.matrix(rows), categories

    def vector(self, row: Mapping[str, Any]) -> list[float]:
        result: list[float] = []
        for name in self.features:
            if name in self.categorical:
                value = str(row.get(name, ""))
                result.extend(1.0 if value == category else 0.0 for category in self.categories[name])
            else:
                result.append(_number(row.get(name), field=name))
        return result

    def matrix(self, rows: Iterable[Mapping[str, Any]]) -> list[list[float]]:
        return [self.vector(row) for row in rows]

    def predict_rows(self, rows: Sequence[Mapping[str, Any]]) -> list[float]:
        values = [float(value) for value in self.estimator.predict(self.matrix(rows))]
        if self.clip_min is not None:
            values = [max(self.clip_min, value) for value in values]
        if self.clip_max is not None:
            values = [min(self.clip_max, value) for value in values]
        return values

    def predict_one(self, row: Mapping[str, Any]) -> float:
        return self.predict_rows([row])[0]


def anomaly_sequences(
    rows: Sequence[Mapping[str, Any]],
    *,
    windows: int = ANOMALY_WINDOWS,
) -> tuple[list[list[float]], list[dict[str, Any]]]:
    """로봇별 최근 6개 10초 창을 54차원 한 행으로 만든다."""

    grouped: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        key = (str(row.get("run_id")), str(row.get("robot_id")))
        grouped.setdefault(key, []).append(row)
    vectors: list[list[float]] = []
    metadata: list[dict[str, Any]] = []
    for (run_id, robot_id), items in sorted(grouped.items()):
        items.sort(key=lambda item: _number(item.get("t_end"), field="t_end"))
        for end in range(windows - 1, len(items)):
            chunk = items[end - windows + 1:end + 1]
            vector = [
                _number(item.get(feature), field=feature)
                for item in chunk
                for feature in ANOMALY_WINDOW_FEATURES
            ]
            current = chunk[-1]
            vectors.append(vector)
            metadata.append({
                "run_id": run_id,
                "robot_id": robot_id,
                "t_end": _number(current.get("t_end"), field="t_end"),
                "is_fault": int(_number(current.get("is_fault", 0), field="is_fault")),
                "fault_type": current.get("fault_type"),
                "stall_rule": int(_number(current.get("stall_rule", 0), field="stall_rule")),
            })
    if not vectors:
        raise ModelingError(f"이상 탐지에는 로봇별 최소 {windows}개 창이 필요합니다")
    return vectors, metadata


@dataclass
class AnomalyAutoencoder:
    scaler: Any
    estimator: Any
    threshold: float
    feature_names: list[str]
    consecutive: int = 3

    def reconstruction(self, matrix: Sequence[Sequence[float]]):
        import numpy as np

        values = np.asarray(matrix, dtype=float)
        scaled = self.scaler.transform(values)
        rebuilt = self.estimator.predict(scaled)
        contributions = (scaled - rebuilt) ** 2
        return contributions.mean(axis=1), contributions

    def score(self, matrix: Sequence[Sequence[float]]) -> list[float]:
        errors, _ = self.reconstruction(matrix)
        denominator = max(float(self.threshold), 1e-12)
        return [min(1.0, max(0.0, float(value) / denominator)) for value in errors]

    def reasons(self, vector: Sequence[float], *, limit: int = 3) -> list[tuple[str, float]]:
        _, contributions = self.reconstruction([vector])
        pairs = list(zip(self.feature_names, (float(value) for value in contributions[0])))
        pairs.sort(key=lambda item: item[1], reverse=True)
        return pairs[:limit]


def choose_threshold(normal_errors: Sequence[float], *, max_fpr: float = 0.05) -> float:
    """정상 검증 창 FPR 상한을 지키는 가장 낮은 관측 임계값."""

    if not normal_errors:
        raise ModelingError("정상 검증 재구성 오차가 없습니다")
    ordered = sorted(_number(value, field="reconstruction_error") for value in normal_errors)
    allowed = math.floor(len(ordered) * max_fpr)
    index = max(0, len(ordered) - allowed - 1)
    return ordered[index]
