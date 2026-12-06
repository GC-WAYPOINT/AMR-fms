"""AIS-13 정상 시계열로 LSTM-Autoencoder 후보를 학습한다."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import torch
from torch import nn

from ai.model_card import create_model_card, save_model_card
from ai.modeling import (
    ANOMALY_FEATURES, ANOMALY_WINDOW_FEATURES, ANOMALY_WINDOWS,
    ModelingError, choose_threshold, dataset_seeds, read_records, split_records,
)
from ai.resumable import checkpoint_store, fit_epochs, resume_default
from ai.train_common import print_card


def anomaly_tensor(rows: Sequence[Mapping[str, Any]], windows: int = ANOMALY_WINDOWS):
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault((str(row.get("run_id")), str(row.get("robot_id"))), []).append(row)
    matrix, metadata = [], []
    for (run_id, robot_id), items in sorted(groups.items()):
        try:
            items.sort(key=lambda row: float(row["t_end"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ModelingError("LSTM-AE에는 숫자 t_end가 필요합니다") from exc
        for end in range(windows - 1, len(items)):
            chunk = items[end - windows + 1:end + 1]
            values = []
            for row in chunk:
                vector = []
                for feature in ANOMALY_WINDOW_FEATURES:
                    try:
                        value = float(row[feature])
                    except (KeyError, TypeError, ValueError) as exc:
                        raise ModelingError(f"LSTM-AE 특징 {feature}가 없습니다") from exc
                    if not np.isfinite(value):
                        raise ModelingError(f"LSTM-AE 특징 {feature}는 유한해야 합니다")
                    vector.append(value)
                values.append(vector)
            current = chunk[-1]
            matrix.append(values)
            metadata.append({
                "run_id": run_id, "robot_id": robot_id,
                "t_end": float(current["t_end"]),
                "is_fault": int(current.get("is_fault", 0)),
            })
    if not matrix:
        raise ModelingError(f"LSTM-AE에는 로봇별 최소 {windows}개 창이 필요합니다")
    return np.asarray(matrix, dtype=np.float32), metadata


class LSTMAnomalyAutoencoder(nn.Module):
    def __init__(self, mean, std, hidden: int = 32):
        super().__init__()
        features = len(ANOMALY_WINDOW_FEATURES)
        self.register_buffer("mean", torch.as_tensor(mean, dtype=torch.float32))
        self.register_buffer("std", torch.as_tensor(std, dtype=torch.float32))
        self.encoder = nn.LSTM(features, hidden, batch_first=True)
        self.decoder = nn.LSTM(hidden, hidden, batch_first=True)
        self.output = nn.Linear(hidden, features)

    def forward(self, values):
        scaled = (values - self.mean) / self.std
        encoded, _ = self.encoder(scaled)
        latent = encoded[:, -1:, :].expand(-1, values.shape[1], -1)
        decoded, _ = self.decoder(latent)
        rebuilt = self.output(decoded)
        return rebuilt * self.std + self.mean


def _errors(model: nn.Module, matrix: torch.Tensor) -> list[float]:
    with torch.no_grad():
        rebuilt = model(matrix)
        values = ((matrix - rebuilt) ** 2).mean(dim=(1, 2))
    return [float(value) for value in values]


def train(
    data_dir: str,
    out_dir: str,
    *,
    seed: int = 0,
    commit: str = "unknown",
    windows: int = ANOMALY_WINDOWS,
    hidden: int = 32,
    epochs: int = 50,
    patience: int = 5,
    learning_rate: float = 1e-3,
    checkpoint_dir: str | None = None,
    resume: bool = False,
):
    torch.manual_seed(seed)
    np.random.seed(seed)
    torch.set_num_threads(1)
    records, manifest = read_records(data_dir, "anomaly")
    train_rows, validation_rows = split_records(records)
    train_matrix, train_meta = anomaly_tensor(train_rows, windows)
    validation_matrix, validation_meta = anomaly_tensor(validation_rows, windows)
    normal_indices = [index for index, row in enumerate(train_meta) if not row["is_fault"]]
    validation_normal = [index for index, row in enumerate(validation_meta) if not row["is_fault"]]
    if not normal_indices or not validation_normal:
        raise ModelingError("LSTM-AE 학습과 임계치 결정에는 정상 창이 필요합니다")
    normal = train_matrix[normal_indices]
    mean = normal.mean(axis=(0, 1))
    std = np.maximum(normal.std(axis=(0, 1)), 1e-6)
    model = LSTMAnomalyAutoencoder(mean, std, hidden)
    optimizer = torch.optim.Adam(model.parameters(), lr=learning_rate)
    loss_fn = nn.MSELoss()
    train_x = torch.from_numpy(normal)
    val_x = torch.from_numpy(validation_matrix[validation_normal])

    def step() -> float:
        model.train()
        optimizer.zero_grad()
        loss = loss_fn(model(train_x), train_x)
        loss.backward()
        optimizer.step()
        model.eval()
        with torch.no_grad():
            return float(loss_fn(model(val_x), val_x))

    # AIS-17: 선점 뒤 재개. 데이터셋 해시·설정이 같은 실행의 체크포인트만 잇는다.
    run_key = json.dumps({"dataset": manifest.get("sha256"), "windows": windows, "hidden": hidden, "epochs": epochs,
                          "patience": patience, "seed": seed, "lr": learning_rate}, sort_keys=True)
    model, completed = fit_epochs(model, optimizer, step, epochs=epochs, patience=patience,
                                  store=checkpoint_store(checkpoint_dir, "anomaly-lstm-ae"), run_key=run_key,
                                  resume=resume)
    all_errors = _errors(model, torch.from_numpy(validation_matrix))
    normal_errors = [all_errors[index] for index in validation_normal]
    threshold = choose_threshold(normal_errors, max_fpr=0.05)
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    example = torch.from_numpy(validation_matrix[:1])
    torch.jit.trace(model, example).save(str(target / "model.pt"))
    name = target.name
    card = create_model_card(
        name=name, kind="anomaly", version=name,
        features=ANOMALY_FEATURES,
        metrics={
            "val_normal_mse": float(np.mean(normal_errors)),
            "val_fpr": sum(error > threshold for error in normal_errors) / len(normal_errors),
        },
        dataset_version=str(manifest.get("version", "unknown")),
        dataset_sha256=str(manifest.get("sha256", "")),
        seeds=dataset_seeds(manifest),
        params={
            "algorithm": "lstm_autoencoder", "windows": windows,
            "hidden": hidden, "layers": 1, "optimizer": "adam",
            "learning_rate": learning_rate, "epochs": epochs,
            "completed_epochs": completed, "patience": patience, "seed": seed,
        },
        commit=commit, accepted=False, threshold=threshold,
        scaler={"mean": mean.tolist(), "std": std.tolist()},
    )
    save_model_card(target / "model_card.json", card)
    with (target / "eval.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["run_id", "robot_id", "t_end", "is_fault", "reconstruction_error"])
        for meta, error in zip(validation_meta, all_errors):
            writer.writerow([meta["run_id"], meta["robot_id"], meta["t_end"], meta["is_fault"], error])
    return card


def main() -> None:
    parser = argparse.ArgumentParser(description="LSTM-Autoencoder 이상 탐지 후보 학습")
    parser.add_argument("--data", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--windows", type=int, default=ANOMALY_WINDOWS)
    parser.add_argument("--hidden", type=int, default=32)
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--patience", type=int, default=5)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--commit", default="unknown")
    parser.add_argument("--checkpoint-dir", help="epoch 체크포인트 폴더 (기본: 환경변수 CHECKPOINT_DIR, 없으면 저장 안 함)")
    parser.add_argument("--resume", action="store_true", default=resume_default(),
                        help="체크포인트가 있으면 다음 epoch 부터 잇는다 (기본: AMR_RESUME=1 이면 켜짐)")
    args = parser.parse_args()
    print_card(train(
        args.data, args.out, seed=args.seed, commit=args.commit,
        windows=args.windows, hidden=args.hidden, epochs=args.epochs,
        patience=args.patience, checkpoint_dir=args.checkpoint_dir, resume=args.resume,
    ))


if __name__ == "__main__":
    main()
