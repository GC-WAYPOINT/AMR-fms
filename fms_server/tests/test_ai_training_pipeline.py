"""세 AI 학습 CLI의 최소 산출물 통합 시험."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from ai.model_card import create_model_card, load_model_card, save_model_card
from ai.export_onnx import _torch_input_contract, export as export_onnx
from ai.train_anomaly import train as train_anomaly
from ai.train_battery import train as train_battery
from ai.train_congestion import train as train_congestion


def _manifest(path):
    value = {
        "version": "test-v1", "sha256": "a" * 64,
        "runs": [
            {"run_id": "train-run", "seed": 101, "split": "train"},
            {"run_id": "val-run", "seed": 102, "split": "val"},
        ],
    }
    (path / "manifest.json").write_text(json.dumps(value), encoding="utf-8")


def _congestion(index, split):
    queue = index % 5
    return {
        "run_id": f"{split}-run", "split": split, "map_id": "map-1",
        "entries_1m": index % 8, "entries_3m": index % 12,
        "queue_len": queue, "queue_len_dir": queue // 2,
        "reserved_ahead": index % 3, "avg_pass_s": 5 + index % 4,
        "occupied": index % 2, "occ_elapsed_s": index % 20,
        "eta_to_wait_s": index % 30, "order_density": (index % 6) / 2,
        "moving_robots": index % 10, "floor_cap": 10,
        "zone_id": f"zone-{index % 2}", "direction": "east" if index % 2 else "west",
        "wait_s": queue * 3 + index % 2,
    }


def _battery(index, split):
    return {
        "run_id": f"{split}-run", "split": split,
        "soc_now": 80 - index % 10, "plan_dist_m": 10 + index,
        "drain_rate_5m": 0.3, "n_actions": index % 3, "action_s": index % 3 * 5,
        "zones_on_path": index % 2, "exp_wait_s": index % 10, "floors": index % 2,
        "soc_end": 78 - index % 10 - index * 0.01,
    }


def _anomaly(index, split):
    return {
        "run_id": f"{split}-run", "robot_id": "AMR-001", "split": split, "t_end": index,
        "v_mean": 0.5 + index * 0.001, "v_cmd_ratio": 0.8, "disp_m": 4.0,
        "released_ahead": 1, "waiting": 0, "stop_s": 0,
        "soc_slope": -0.2, "pose_jump": 0.01, "loc_score": 0.95,
        "is_fault": 0, "fault_type": None, "stall_rule": 0,
    }


def test_all_training_commands_write_model_and_card(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    _manifest(data)
    pd.DataFrame([*(_congestion(i, "train") for i in range(50)),
                  *(_congestion(i, "val") for i in range(20))]).to_parquet(data / "congestion.parquet")
    pd.DataFrame([*(_battery(i, "train") for i in range(50)),
                  *(_battery(i, "val") for i in range(20))]).to_parquet(data / "battery.parquet")
    pd.DataFrame([*(_anomaly(i, "train") for i in range(20)),
                  *(_anomaly(i, "val") for i in range(12))]).to_parquet(data / "anomaly.parquet")

    outputs = [
        ("congestion", tmp_path / "models" / "congestion" / "map-v1"),
        ("battery", tmp_path / "models" / "battery" / "v1"),
        ("anomaly", tmp_path / "models" / "anomaly" / "v1"),
    ]
    train_congestion(str(data), "map-1", str(outputs[0][1]), seed=7)
    train_battery(str(data), str(outputs[1][1]), seed=7)
    train_anomaly(str(data), str(outputs[2][1]), seed=7)

    cards = {}
    for kind, output in outputs:
        assert (output / "model.joblib").is_file()
        card = load_model_card(output / "model_card.json")
        cards[kind] = card
        assert card["kind"] == kind and card["accepted"] is False
    assert set(cards["battery"]["metrics"]["candidate_val_mae"]) == {"lightgbm", "mlp"}
    assert cards["battery"]["params"]["algorithm"] in {"lightgbm", "mlp"}

    onnx_path = export_onnx(outputs[0][1])
    assert onnx_path.is_file()
    assert len((outputs[0][1] / "model.onnx.sha256").read_text().strip()) == 64
    contract = json.loads((outputs[0][1] / "onnx.json").read_text())
    assert contract["source_artifact"] == "model.joblib"
    assert contract["input"]["shape"] == [None, 16]


def test_torchscript_candidate_exports_with_card_input_contract(tmp_path):
    torch = pytest.importorskip("torch")

    class TemporalCandidate(torch.nn.Module):
        def forward(self, values):
            return values.mean(dim=(1, 2))

    output = tmp_path / "models" / "congestion" / "lstm-v1"
    output.mkdir(parents=True)
    example = torch.zeros((1, 3, 2), dtype=torch.float32)
    torch.jit.trace(TemporalCandidate(), example).save(str(output / "model.pt"))
    card = create_model_card(
        name="lstm-v1", kind="congestion", version="lstm-v1",
        features=["queue", "wait"], metrics={"val_mae": 1.0},
        dataset_version="dataset-v1", dataset_sha256="a" * 64,
        seeds={"train_seeds": [1], "validation_seeds": [2]},
        params={"algorithm": "lstm", "window": 3}, commit="abc123",
    )
    save_model_card(output / "model_card.json", card)

    onnx_path = export_onnx(output)

    assert onnx_path.is_file()
    contract = json.loads((output / "onnx.json").read_text())
    assert contract["source_artifact"] == "model.pt"
    assert contract["input"]["shape"] == [None, 3, 2]


def test_torch_input_contract_supports_all_temporal_candidates():
    common = {"features": ["a", "b"]}
    assert _torch_input_contract({**common, "params": {"algorithm": "lstm", "window": 3}})[0] == [1, 3, 2]
    assert _torch_input_contract({
        **common, "params": {"algorithm": "tgcn", "window": 4, "graph_nodes": ["n1", "n2"]},
    })[0] == [1, 4, 2, 2]
    assert _torch_input_contract({
        "features": [f"f{i}" for i in range(12)],
        "params": {"algorithm": "lstm_autoencoder", "windows": 3},
    })[0] == [1, 3, 4]
