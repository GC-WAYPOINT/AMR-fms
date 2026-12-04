"""AI-1 점유 존 예상 대기 학습 CLI."""
from __future__ import annotations

import argparse
from pathlib import Path

from ai.modeling import (
    CONGESTION_CATEGORICAL, CONGESTION_FEATURES,
    mean_absolute_error, read_records, split_records,
)
from ai.train_common import fit_hist_regressor, print_card, save_importance, save_training_result


def train(data_dir: str, map_id: str, out_dir: str, *, seed: int = 0, commit: str = "unknown"):
    records, manifest = read_records(data_dir, "congestion")
    records = [row for row in records if str(row.get("map_id")) == map_id]
    train_rows, validation_rows = split_records(records)
    model, params, metrics = fit_hist_regressor(
        train_rows, validation_rows, features=CONGESTION_FEATURES,
        categorical=CONGESTION_CATEGORICAL, target="wait_s", seed=seed,
    )
    actual = [float(row["wait_s"]) for row in validation_rows]
    baseline = [
        (float(row["queue_len"]) + float(row["reserved_ahead"])) * float(row["avg_pass_s"])
        for row in validation_rows
    ]
    metrics["val_baseline_mae"] = mean_absolute_error(actual, baseline)
    metrics["val_improvement"] = (
        1.0 - metrics["val_mae"] / metrics["val_baseline_mae"]
        if metrics["val_baseline_mae"] else 0.0
    )
    name = Path(out_dir).name
    card = save_training_result(
        out_dir=out_dir, model=model, name=name, kind="congestion", version=name,
        features=CONGESTION_FEATURES, metrics=metrics, manifest=manifest,
        params=params, commit=commit, map_id=map_id,
    )
    save_importance(Path(out_dir) / "importance.csv", model, validation_rows, "wait_s", seed=seed)
    return card


def main() -> None:
    parser = argparse.ArgumentParser(description="혼잡 예상 대기 모델 학습")
    parser.add_argument("--data", required=True)
    parser.add_argument("--map", required=True, dest="map_id")
    parser.add_argument("--out", required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--commit", default="unknown")
    args = parser.parse_args()
    print_card(train(args.data, args.map_id, args.out, seed=args.seed, commit=args.commit))


if __name__ == "__main__":
    main()
