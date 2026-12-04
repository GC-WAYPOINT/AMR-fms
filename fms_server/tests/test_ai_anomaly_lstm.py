"""AIS-13 실제 LSTM-Autoencoder 학습 시험."""
from __future__ import annotations

import json

import pandas as pd
import torch

from ai.train_anomaly_lstm import anomaly_tensor, train


def _row(index: int, split: str):
    return {
        "run_id": f"{split}-run", "robot_id": "AMR-001", "split": split,
        "t_end": index * 10, "v_mean": 0.5 + index * 0.001,
        "v_cmd_ratio": 0.8, "disp_m": 4.0, "released_ahead": 1,
        "waiting": 0, "stop_s": 0, "soc_slope": -0.2,
        "pose_jump": 0.01, "loc_score": 0.95,
        "is_fault": 0, "fault_type": None, "stall_rule": 0,
    }


def test_lstm_autoencoder_writes_reconstructing_torchscript(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    manifest = {
        "version": "anomaly-lstm-v1", "sha256": "d" * 64,
        "runs": [
            {"run_id": "train-run", "seed": 101, "split": "train"},
            {"run_id": "val-run", "seed": 102, "split": "val"},
        ],
    }
    (data / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    pd.DataFrame([
        *(_row(index, "train") for index in range(18)),
        *(_row(index, "val") for index in range(14)),
    ]).to_parquet(data / "anomaly.parquet")
    output = tmp_path / "lstm-ae-v1"

    card = train(
        str(data), str(output), seed=3,
        windows=4, hidden=6, epochs=3, patience=2,
    )

    assert card["params"]["algorithm"] == "lstm_autoencoder"
    assert card["accepted"] is False
    assert card["threshold"] >= 0
    assert (output / "eval.csv").is_file()
    matrix, _ = anomaly_tensor([_row(index, "val") for index in range(14)], windows=4)
    model = torch.jit.load(str(output / "model.pt"))
    rebuilt = model(torch.from_numpy(matrix[:2]))
    assert rebuilt.shape == torch.Size([2, 4, 9])
    assert torch.isfinite(rebuilt).all()
