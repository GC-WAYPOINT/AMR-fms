"""AI-3 정상 창 기반 MLP Autoencoder 학습 CLI."""
from __future__ import annotations

import argparse
from pathlib import Path

from ai.modeling import (
    ANOMALY_FEATURES, AnomalyAutoencoder, anomaly_sequences, choose_threshold,
    read_records, split_records,
)
from ai.train_common import print_card, save_training_result


def train(data_dir: str, out_dir: str, *, seed: int = 0, commit: str = "unknown"):
    import numpy as np
    from sklearn.neural_network import MLPRegressor
    from sklearn.preprocessing import StandardScaler

    records, manifest = read_records(data_dir, "anomaly")
    train_rows, validation_rows = split_records(records)
    x_train, train_meta = anomaly_sequences(train_rows)
    x_validation, validation_meta = anomaly_sequences(validation_rows)
    normal_train = np.asarray([row for row, meta in zip(x_train, train_meta) if not meta["is_fault"]])
    normal_validation = np.asarray([row for row, meta in zip(x_validation, validation_meta) if not meta["is_fault"]])
    if not len(normal_train) or not len(normal_validation):
        raise ValueError("정상 train/val 시퀀스가 모두 필요합니다")
    scaler = StandardScaler().fit(normal_train)
    scaled = scaler.transform(normal_train)
    estimator = MLPRegressor(
        hidden_layer_sizes=(32, 8, 32), activation="relu", solver="adam",
        learning_rate_init=1e-3, batch_size=min(256, len(normal_train)),
        max_iter=30, early_stopping=len(normal_train) >= 50,
        random_state=seed,
    ).fit(scaled, scaled)
    provisional = AnomalyAutoencoder(scaler, estimator, 1.0, ANOMALY_FEATURES)
    normal_errors, _ = provisional.reconstruction(normal_validation)
    threshold = choose_threshold([float(value) for value in normal_errors], max_fpr=0.05)
    model = AnomalyAutoencoder(scaler, estimator, threshold, ANOMALY_FEATURES)
    metrics = {
        "val_normal_windows": len(normal_validation),
        "val_threshold": threshold,
        "val_fpr": sum(float(value) > threshold for value in normal_errors) / len(normal_errors),
    }
    params = {
        "hidden_layer_sizes": [32, 8, 32], "learning_rate_init": 1e-3,
        "batch_size": min(256, len(normal_train)), "max_iter": 30,
        "random_state": seed, "consecutive": 3,
    }
    scaler_card = {
        "mean": [float(value) for value in scaler.mean_],
        "scale": [float(value) for value in scaler.scale_],
    }
    name = Path(out_dir).name
    return save_training_result(
        out_dir=out_dir, model=model, name=name, kind="anomaly", version=name,
        features=ANOMALY_FEATURES, metrics=metrics, manifest=manifest,
        params=params, commit=commit, scaler=scaler_card, threshold=threshold,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="이상 탐지 Autoencoder 학습")
    parser.add_argument("--data", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--commit", default="unknown")
    args = parser.parse_args()
    print_card(train(args.data, args.out, seed=args.seed, commit=args.commit))


if __name__ == "__main__":
    main()
