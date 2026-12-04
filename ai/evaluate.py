"""평가 seed 결과로 모델 채택 여부를 결정하고 model_card를 갱신한다."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ai.model_card import load_model_card, save_model_card
from ai.modeling import anomaly_sequences, mean_absolute_error, read_records


def _regression_baseline(kind: str, row: Mapping[str, Any]) -> float:
    if kind == "congestion":
        return (float(row["queue_len"]) + float(row["reserved_ahead"])) * float(row["avg_pass_s"])
    return max(0.0, min(100.0,
        float(row["soc_now"])
        - float(row["plan_dist_m"]) * float(row.get("rule_drain_per_m", 0.02))
        - (float(row["action_s"]) + float(row["exp_wait_s"])) * float(row.get("rule_idle_per_s", 0.002))
    ))


def _evaluate_regression(model, card: dict, records: list[dict]) -> tuple[dict, list[dict]]:
    kind = card["kind"]
    target = "wait_s" if kind == "congestion" else "soc_end"
    if kind == "congestion" and card.get("map_id"):
        records = [row for row in records if str(row.get("map_id")) == str(card["map_id"])]
    actual = [float(row[target]) for row in records]
    predicted = model.predict_rows(records)
    baseline = [_regression_baseline(kind, row) for row in records]
    mae = mean_absolute_error(actual, predicted)
    baseline_mae = mean_absolute_error(actual, baseline)
    metrics: dict[str, Any] = {
        "mae": mae, "baseline_mae": baseline_mae,
        "improvement": 1.0 - mae / baseline_mae if baseline_mae else 0.0,
    }
    if kind == "congestion":
        groups: dict[str, list[int]] = {}
        for index, row in enumerate(records):
            key = f"{row.get('robots', 'unknown')}-{row.get('pattern', 'unknown')}"
            groups.setdefault(key, []).append(index)
        metrics["by_group"] = {}
        no_regression = True
        for key, indices in groups.items():
            model_mae = mean_absolute_error([actual[i] for i in indices], [predicted[i] for i in indices])
            rule_mae = mean_absolute_error([actual[i] for i in indices], [baseline[i] for i in indices])
            metrics["by_group"][key] = [model_mae, rule_mae]
            no_regression = no_regression and model_mae <= rule_mae
        accepted = metrics["improvement"] >= 0.20 and no_regression
    else:
        accepted = mae <= 5.0 and mae < baseline_mae
    output = [
        {**row, "prediction": prediction, "baseline": rule, "actual": truth}
        for row, prediction, rule, truth in zip(records, predicted, baseline, actual)
    ]
    return {**metrics, "accepted": accepted}, output


def _consecutive_flags(scores: Sequence[float], threshold: float, count: int = 3) -> list[int]:
    streak = 0
    result = []
    for score in scores:
        streak = streak + 1 if score > threshold else 0
        result.append(int(streak >= count))
    return result


def _evaluate_anomaly(model, records: list[dict]) -> tuple[dict, list[dict]]:
    matrix, metadata = anomaly_sequences(records)
    errors, _ = model.reconstruction(matrix)
    scores = model.score(matrix)
    flags = [0] * len(metadata)
    groups: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(metadata):
        groups.setdefault((row["run_id"], row["robot_id"]), []).append(index)
    for indices in groups.values():
        values = _consecutive_flags([float(errors[i]) for i in indices], model.threshold, model.consecutive)
        for index, value in zip(indices, values):
            flags[index] = value
    normal = [index for index, row in enumerate(metadata) if not row["is_fault"]]
    fpr = sum(flags[index] for index in normal) / len(normal) if normal else 1.0
    baseline_fpr = sum(metadata[index]["stall_rule"] for index in normal) / len(normal) if normal else 1.0
    events: list[list[int]] = []
    for indices in groups.values():
        current: list[int] = []
        current_type = None
        for index in indices:
            row = metadata[index]
            if row["is_fault"] and (not current or row["fault_type"] == current_type):
                current.append(index)
                current_type = row["fault_type"]
            else:
                if current:
                    events.append(current)
                current = [index] if row["is_fault"] else []
                current_type = row["fault_type"] if current else None
        if current:
            events.append(current)
    detected = []
    delays = []
    by_type: dict[str, list[int]] = {}
    for event in events:
        hits = [index for index in event if flags[index]]
        hit = int(bool(hits))
        detected.append(hit)
        kind = str(metadata[event[0]].get("fault_type") or "unknown")
        by_type.setdefault(kind, []).append(hit)
        if hits:
            delays.append(max(0.0, metadata[hits[0]]["t_end"] - metadata[event[0]]["t_end"]))
    recall = sum(detected) / len(detected) if detected else 0.0
    delay_s = max(delays) if delays else float("inf")
    metrics = {
        "recall": recall, "fpr": fpr, "delay_s": delay_s,
        "baseline_fpr": baseline_fpr,
        "by_type": {key: sum(values) / len(values) for key, values in by_type.items()},
    }
    metrics["accepted"] = recall >= 0.90 and fpr <= 0.05 and delay_s <= 60 and fpr < baseline_fpr
    output = [
        {**row, "reconstruction_error": float(error), "score": score, "detected": flag}
        for row, error, score, flag in zip(metadata, errors, scores, flags)
    ]
    return metrics, output


def evaluate(model_dir: str | Path, data_dir: str | Path | None = None) -> dict[str, Any]:
    import joblib

    directory = Path(model_dir)
    card = load_model_card(directory / "model_card.json")
    source = Path(data_dir) if data_dir else Path("datasets") / str(card["dataset"]["version"])
    records, _ = read_records(source, card["kind"])
    model = joblib.load(directory / "model.joblib")
    if card["kind"] == "anomaly":
        metrics, output = _evaluate_anomaly(model, records)
    else:
        metrics, output = _evaluate_regression(model, card, records)
    accepted = bool(metrics.pop("accepted"))
    card["metrics"] = {**card.get("metrics", {}), **metrics}
    card["accepted"] = accepted
    save_model_card(directory / "model_card.json", card)
    if output:
        keys = sorted({key for row in output for key in row})
        with (directory / "eval.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=keys)
            writer.writeheader()
            writer.writerows(output)
    return card


def main() -> None:
    parser = argparse.ArgumentParser(description="평가 seed로 AI 모델 채택 여부 결정")
    parser.add_argument("model_dir")
    parser.add_argument("--data")
    parser.add_argument("--seeds", default="901,902,903", help="기록용 평가 seed 목록")
    args = parser.parse_args()
    card = evaluate(args.model_dir, args.data)
    card["metrics"]["eval_seeds"] = [int(value) for value in args.seeds.split(",") if value]
    save_model_card(Path(args.model_dir) / "model_card.json", card)
    print(json.dumps(card, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
