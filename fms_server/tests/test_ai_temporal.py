"""AIS-09 실제 LSTM 학습과 TorchScript 산출물 시험."""
from __future__ import annotations

import json

import pandas as pd
import pytest
import torch

from ai.compare_temporal import compare_cards
from ai.model_card import load_model_card
from ai.temporal import TEMPORAL_FEATURES, graph_sequences, zone_sequences
from ai.train_congestion_temporal import train


def _row(index: int, split: str, zone: str = "zone-1"):
    queue = (index // 3) % 4
    return {
        "run_id": f"{split}-run", "split": split, "map_id": "map-1",
        "zone_id": zone, "direction": "east", "t_assign": index * 60,
        "entries_1m": index % 8, "entries_3m": index % 12,
        "queue_len": queue, "queue_len_dir": queue,
        "reserved_ahead": index % 2, "avg_pass_s": 4.0,
        "occupied": int(queue > 0), "occ_elapsed_s": index % 20,
        "eta_to_wait_s": index % 10, "order_density": (index % 5) / 2,
        "moving_robots": 2 + index % 3, "floor_cap": 10,
        "wait_s": queue * 4.0 + index % 2,
    }


def test_lstm_training_writes_loadable_torchscript(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    manifest = {
        "version": "temporal-v1", "sha256": "b" * 64,
        "runs": [
            {"run_id": "train-run", "seed": 101, "split": "train"},
            {"run_id": "val-run", "seed": 102, "split": "val"},
        ],
    }
    (data / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    pd.DataFrame([
        *(_row(index, "train") for index in range(28)),
        *(_row(index, "val") for index in range(22)),
    ]).to_parquet(data / "congestion.parquet")
    output = tmp_path / "lstm-v1"

    card = train(
        str(data), "map-1", str(output), seed=7,
        window=5, hidden=8, epochs=4, patience=2,
    )

    assert (output / "model.pt").is_file()
    assert (output / "eval.csv").is_file()
    assert card["params"]["algorithm"] == "lstm"
    assert card["params"]["completed_epochs"] <= 4
    assert set(card["features"]) == set(TEMPORAL_FEATURES)
    assert load_model_card(output / "model_card.json")["accepted"] is False
    rows = [_row(index, "val") for index in range(22)]
    matrix, _, _ = zone_sequences(rows, window=5)
    model = torch.jit.load(str(output / "model.pt"))
    prediction = model(torch.from_numpy(matrix[:2]))
    assert prediction.shape == (2,)
    assert torch.isfinite(prediction).all() and (prediction >= 0).all()


def test_tgcn_training_uses_multiple_zone_graph(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    manifest = {
        "version": "tgcn-v1", "sha256": "c" * 64,
        "runs": [
            {"run_id": "train-run", "seed": 101, "split": "train"},
            {"run_id": "val-run", "seed": 102, "split": "val"},
        ],
    }
    (data / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    rows = []
    for split, count in (("train", 18), ("val", 14)):
        for index in range(count):
            rows.append(_row(index * 2, split, "zone-1"))
            rows.append(_row(index * 2 + 1, split, "zone-2"))
    pd.DataFrame(rows).to_parquet(data / "congestion.parquet")
    output = tmp_path / "tgcn-v1"

    card = train(
        str(data), "map-1", str(output), seed=9, algorithm="tgcn",
        window=4, hidden=6, epochs=3, patience=2,
    )

    assert card["params"]["algorithm"] == "tgcn"
    assert card["params"]["graph_nodes"] == ["zone-1", "zone-2"]
    model = torch.jit.load(str(output / "model.pt"))
    matrix, _, _, _, nodes, _ = graph_sequences(
        [_row(index * 2, "val", "zone-1") for index in range(8)]
        + [_row(index * 2 + 1, "val", "zone-2") for index in range(8)],
        window=4,
    )
    prediction = model(torch.from_numpy(matrix[:2]))
    assert nodes == ["zone-1", "zone-2"]
    assert prediction.shape == (2, 2)
    assert torch.isfinite(prediction).all()


def test_temporal_comparison_selects_lower_validation_mae_without_activation():
    result = compare_cards(
        {"metrics": {"val_mae": 3.0, "val_baseline_mae": 6.0}},
        {"metrics": {"val_mae": 2.0, "val_baseline_mae": 6.0}},
    )

    assert result["selected"] == "tgcn"
    assert result["candidate_val_mae"] == {"lstm": 3.0, "tgcn": 2.0}
    assert result["selected_improvement"] == pytest.approx(2 / 3)
    assert result["auto_activated"] is False
