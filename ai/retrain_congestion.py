"""AIS-11 트래픽 제어 로그를 합쳐 혼잡 모델 v2를 재학습한다."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from ai.modeling import (
    CONGESTION_CATEGORICAL, CONGESTION_FEATURES, ModelingError,
    mean_absolute_error, read_records, split_records,
)
from ai.model_card import load_model_card
from ai.train_common import (
    fit_hist_regressor, print_card, save_importance, save_training_result,
)


def _controlled(row: Mapping[str, Any]) -> bool:
    if row.get("traffic_control") is True:
        return True
    condition = str(row.get("condition", "")).strip().lower()
    return condition in {"3", "4", "③", "④", "controlled", "ai", "traffic"}


def _combined_manifest(
    base: Mapping[str, Any], controlled: Mapping[str, Any], *, version: str,
) -> dict[str, Any]:
    digest = hashlib.sha256(
        (str(base.get("sha256", "")) + str(controlled.get("sha256", ""))).encode("ascii")
    ).hexdigest()
    runs = [*base.get("runs", []), *controlled.get("runs", [])]
    return {"version": version, "sha256": digest, "runs": runs}


def _evaluate(model, rows: Sequence[Mapping[str, Any]]):
    actual = [float(row["wait_s"]) for row in rows]
    predicted = model.predict_rows(rows)
    baseline = [
        (float(row["queue_len"]) + float(row["reserved_ahead"]))
        * float(row["avg_pass_s"])
        for row in rows
    ]
    return actual, predicted, baseline


def retrain(
    base_dir: str,
    controlled_dir: str,
    map_id: str,
    out_dir: str,
    *,
    v1_model_dir: str | None = None,
    seed: int = 0,
    commit: str = "unknown",
) -> dict[str, Any]:
    base_rows, base_manifest = read_records(base_dir, "congestion")
    controlled_rows, controlled_manifest = read_records(controlled_dir, "congestion")
    base_rows = [row for row in base_rows if str(row.get("map_id")) == map_id]
    controlled_rows = [row for row in controlled_rows if str(row.get("map_id")) == map_id]
    if not controlled_rows:
        raise ModelingError(f"{map_id}의 트래픽 제어 로그가 없습니다")
    if not all(_controlled(row) for row in controlled_rows):
        raise ModelingError("재학습 데이터에는 트래픽 제어 조건 ③·④ 표본만 넣어야 합니다")
    combined = [*base_rows, *controlled_rows]
    train_rows, validation_rows = split_records(combined)
    model, params, metrics = fit_hist_regressor(
        train_rows, validation_rows, features=CONGESTION_FEATURES,
        categorical=CONGESTION_CATEGORICAL, target="wait_s", seed=seed,
    )
    actual, predicted, baseline = _evaluate(model, validation_rows)
    metrics["val_mae"] = mean_absolute_error(actual, predicted)
    metrics["val_baseline_mae"] = mean_absolute_error(actual, baseline)
    metrics["val_improvement"] = (
        1.0 - metrics["val_mae"] / metrics["val_baseline_mae"]
        if metrics["val_baseline_mae"] else 0.0
    )
    comparison: dict[str, Any] = {
        "v2_mae": metrics["val_mae"], "rule_mae": metrics["val_baseline_mae"],
        "replace_recommended": False,
        "auto_activated": False,
    }
    if v1_model_dir:
        import joblib

        v1_dir = Path(v1_model_dir)
        v1_card = load_model_card(v1_dir / "model_card.json")
        if v1_card["kind"] != "congestion":
            raise ModelingError("v1 비교 모델은 congestion 종류여야 합니다")
        if str(v1_card.get("map_id")) != map_id:
            raise ModelingError("v1 비교 모델과 재학습 대상 map_id가 다릅니다")
        v1 = joblib.load(v1_dir / "model.joblib")
        v1_values = v1.predict_rows(validation_rows)
        v1_mae = mean_absolute_error(actual, v1_values)
        comparison["v1_mae"] = v1_mae
        comparison["v1_model"] = v1_card["version"]
        comparison["validation_runs"] = sorted({
            str(row.get("run_id", "")) for row in validation_rows if row.get("run_id")
        })
        comparison["replace_recommended"] = metrics["val_mae"] < v1_mae
        metrics["v1_same_split_mae"] = v1_mae
        metrics["v2_better_than_v1"] = bool(comparison["replace_recommended"])
    target = Path(out_dir)
    version = target.name
    manifest = _combined_manifest(base_manifest, controlled_manifest, version=version)
    params = {
        **params,
        "retraining": "traffic_control_v2",
        "base_dataset": str(base_manifest.get("version", "unknown")),
        "controlled_dataset": str(controlled_manifest.get("version", "unknown")),
    }
    card = save_training_result(
        out_dir=target, model=model, name=version, kind="congestion", version=version,
        features=CONGESTION_FEATURES, metrics=metrics, manifest=manifest,
        params=params, commit=commit, map_id=map_id,
    )
    save_importance(target / "importance.csv", model, validation_rows, "wait_s", seed=seed)
    provenance = {
        "base": {"version": base_manifest.get("version"), "sha256": base_manifest.get("sha256")},
        "controlled": {
            "version": controlled_manifest.get("version"),
            "sha256": controlled_manifest.get("sha256"),
            "rows": len(controlled_rows),
        },
        "map_id": map_id,
    }
    target.mkdir(parents=True, exist_ok=True)
    (target / "provenance.json").write_text(
        json.dumps(provenance, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    comparison.update({"map_id": map_id, "v2_model": version})
    if any(not math.isfinite(float(value)) for key, value in comparison.items() if key.endswith("_mae")):
        raise ModelingError("재학습 비교 MAE는 유한해야 합니다")
    (target / "comparison.json").write_text(
        json.dumps(comparison, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return card


def main() -> None:
    parser = argparse.ArgumentParser(description="트래픽 제어 로그로 혼잡 모델 v2 재학습")
    parser.add_argument("--base", required=True)
    parser.add_argument("--controlled", required=True)
    parser.add_argument("--map", required=True, dest="map_id")
    parser.add_argument("--out", required=True)
    parser.add_argument("--v1-model")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--commit", default="unknown")
    args = parser.parse_args()
    print_card(retrain(
        args.base, args.controlled, args.map_id, args.out,
        v1_model_dir=args.v1_model, seed=args.seed, commit=args.commit,
    ))


if __name__ == "__main__":
    main()
