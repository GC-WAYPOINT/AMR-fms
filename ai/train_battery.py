"""AI-2 작업 완료 시 잔량 학습 CLI."""
from __future__ import annotations

import argparse
from pathlib import Path

from ai.modeling import BATTERY_FEATURES, mean_absolute_error, read_records, split_records
from ai.train_common import fit_battery_candidates, print_card, save_importance, save_training_result


def _baseline(row) -> float:
    return max(0.0, min(100.0,
        float(row["soc_now"])
        - float(row["plan_dist_m"]) * float(row.get("rule_drain_per_m", 0.02))
        - (float(row["action_s"]) + float(row["exp_wait_s"])) * float(row.get("rule_idle_per_s", 0.002))
    ))


def train(data_dir: str, out_dir: str, *, seed: int = 0, commit: str = "unknown"):
    records, manifest = read_records(data_dir, "battery")
    train_rows, validation_rows = split_records(records)
    monotonic = [1, -1, -1, -1, -1, -1, -1, -1]
    model, params, metrics = fit_battery_candidates(
        train_rows, validation_rows, features=BATTERY_FEATURES,
        target="soc_end", seed=seed, monotonic=monotonic,
    )
    actual = [float(row["soc_end"]) for row in validation_rows]
    baseline = [_baseline(row) for row in validation_rows]
    metrics["val_baseline_mae"] = mean_absolute_error(actual, baseline)
    name = Path(out_dir).name
    card = save_training_result(
        out_dir=out_dir, model=model, name=name, kind="battery", version=name,
        features=BATTERY_FEATURES, metrics=metrics, manifest=manifest,
        params=params, commit=commit,
    )
    save_importance(Path(out_dir) / "importance.csv", model, validation_rows, "soc_end", seed=seed)
    return card


def main() -> None:
    parser = argparse.ArgumentParser(description="작업 후 배터리 잔량 모델 학습")
    parser.add_argument("--data", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--commit", default="unknown")
    args = parser.parse_args()
    print_card(train(args.data, args.out, seed=args.seed, commit=args.commit))


if __name__ == "__main__":
    main()
