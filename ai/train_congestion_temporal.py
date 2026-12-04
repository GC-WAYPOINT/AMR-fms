"""AIS-09 혼잡 LSTM 학습 CLI."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import torch

from ai.model_card import create_model_card, save_model_card
from ai.modeling import dataset_seeds, read_records, split_records
from ai.temporal import TEMPORAL_FEATURES, temporal_metrics, train_lstm, train_tgcn
from ai.train_common import print_card


def train(
    data_dir: str,
    map_id: str,
    out_dir: str,
    *,
    seed: int = 0,
    commit: str = "unknown",
    window: int = 15,
    hidden: int = 32,
    epochs: int = 50,
    patience: int = 5,
    algorithm: str = "lstm",
):
    records, manifest = read_records(data_dir, "congestion")
    records = [row for row in records if str(row.get("map_id")) == map_id]
    train_rows, validation_rows = split_records(records)
    trainers = {"lstm": train_lstm, "tgcn": train_tgcn}
    if algorithm not in trainers:
        raise ValueError(f"알 수 없는 시계열 알고리즘입니다: {algorithm}")
    result = trainers[algorithm](
        train_rows, validation_rows, window=window, hidden=hidden,
        epochs=epochs, patience=patience, seed=seed,
    )
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    traced = torch.jit.trace(result.model, result.example)
    traced.save(str(target / "model.pt"))
    metrics = temporal_metrics(result)
    name = target.name
    card = create_model_card(
        name=name, kind="congestion", version=name,
        features=TEMPORAL_FEATURES, metrics=metrics,
        dataset_version=str(manifest.get("version", "unknown")),
        dataset_sha256=str(manifest.get("sha256", "")),
        seeds=dataset_seeds(manifest), params=result.params,
        commit=commit, accepted=False, map_id=map_id,
    )
    save_model_card(target / "model_card.json", card)
    with (target / "eval.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["actual", "prediction", "baseline"])
        writer.writerows(zip(result.actual, result.predicted, result.baseline))
    return card


def main() -> None:
    parser = argparse.ArgumentParser(description="혼잡 LSTM 모델 학습")
    parser.add_argument("--data", required=True)
    parser.add_argument("--map", required=True, dest="map_id")
    parser.add_argument("--out", required=True)
    parser.add_argument("--window", type=int, default=15)
    parser.add_argument("--hidden", type=int, default=32)
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--patience", type=int, default=5)
    parser.add_argument("--algorithm", choices=("lstm", "tgcn"), default="lstm")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--commit", default="unknown")
    args = parser.parse_args()
    print_card(train(
        args.data, args.map_id, args.out, seed=args.seed, commit=args.commit,
        window=args.window, hidden=args.hidden, epochs=args.epochs, patience=args.patience,
        algorithm=args.algorithm,
    ))


if __name__ == "__main__":
    main()
