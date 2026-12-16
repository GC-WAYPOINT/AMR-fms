"""AIS-11 트래픽 제어 로그 v2 재학습 시험."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from ai.modeling import ModelingError
from ai.retrain_congestion import retrain
from ai.train_congestion import train as train_congestion


def _dataset(path, version, prefix, condition, *, controlled):
    path.mkdir()
    manifest = {
        "version": version, "sha256": version[0] * 64,
        "runs": [
            {"run_id": f"{prefix}-train", "seed": 101, "split": "train"},
            {"run_id": f"{prefix}-val", "seed": 102, "split": "val"},
        ],
    }
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    rows = []
    for split, count in (("train", 28), ("val", 16)):
        for index in range(count):
            queue = index % 4
            rows.append({
                "run_id": f"{prefix}-{split}", "split": split, "map_id": "map-1",
                "condition": condition, "traffic_control": controlled,
                "entries_1m": index % 7, "entries_3m": index % 11,
                "queue_len": queue, "queue_len_dir": queue // 2,
                "reserved_ahead": index % 2, "avg_pass_s": 4.0,
                "occupied": index % 2, "occ_elapsed_s": index % 10,
                "eta_to_wait_s": index % 8, "order_density": index % 5,
                "moving_robots": 4, "floor_cap": 10,
                "zone_id": f"zone-{index % 2}", "direction": "east",
                "wait_s": queue * (3.0 if controlled else 5.0),
            })
    pd.DataFrame(rows).to_parquet(path / "congestion.parquet")


def test_retrain_v2_records_controlled_dataset_provenance(tmp_path):
    base, controlled = tmp_path / "base", tmp_path / "controlled"
    _dataset(base, "base-v1", "base", "1", controlled=False)
    _dataset(controlled, "traffic-v2", "traffic", "3", controlled=True)
    output = tmp_path / "map-v2"

    card = retrain(str(base), str(controlled), "map-1", str(output), seed=5)

    assert (output / "model.joblib").is_file()
    assert (output / "comparison.json").is_file()
    provenance = json.loads((output / "provenance.json").read_text())
    assert provenance["controlled"]["version"] == "traffic-v2"
    assert provenance["controlled"]["rows"] == 44
    assert card["params"]["retraining"] == "traffic_control_v2"
    assert card["accepted"] is False


def test_retrain_rejects_dataset_not_marked_as_controlled(tmp_path):
    base, invalid = tmp_path / "base", tmp_path / "invalid"
    _dataset(base, "base-v1", "base", "1", controlled=False)
    _dataset(invalid, "invalid-v2", "invalid", "2", controlled=False)

    with pytest.raises(ModelingError, match="조건 ③·④"):
        retrain(str(base), str(invalid), "map-1", str(tmp_path / "out"))


def test_retrain_compares_v1_on_same_validation_runs_without_auto_activation(tmp_path):
    base, controlled = tmp_path / "base", tmp_path / "controlled"
    _dataset(base, "base-v1", "base", "1", controlled=False)
    _dataset(controlled, "traffic-v2", "traffic", "3", controlled=True)
    v1_dir, output = tmp_path / "map-v1", tmp_path / "map-v2"
    train_congestion(str(base), "map-1", str(v1_dir), seed=5)

    retrain(
        str(base), str(controlled), "map-1", str(output),
        v1_model_dir=str(v1_dir), seed=5,
    )

    comparison = json.loads((output / "comparison.json").read_text())
    assert comparison["v1_model"] == "map-v1"
    assert comparison["validation_runs"] == ["base-val", "traffic-val"]
    assert isinstance(comparison["replace_recommended"], bool)
    assert comparison["auto_activated"] is False


def test_retrain_rejects_v1_from_another_map(tmp_path):
    base, controlled = tmp_path / "base", tmp_path / "controlled"
    _dataset(base, "base-v1", "base", "1", controlled=False)
    _dataset(controlled, "traffic-v2", "traffic", "3", controlled=True)
    v1_dir = tmp_path / "map-v1"
    train_congestion(str(base), "map-1", str(v1_dir), seed=5)
    card_path = v1_dir / "model_card.json"
    card = json.loads(card_path.read_text())
    card["map_id"] = "other-map"
    card_path.write_text(json.dumps(card), encoding="utf-8")

    with pytest.raises(ModelingError, match="map_id"):
        retrain(
            str(base), str(controlled), "map-1", str(tmp_path / "out"),
            v1_model_dir=str(v1_dir), seed=5,
        )
