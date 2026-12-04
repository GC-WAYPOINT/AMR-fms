"""FR-A-17 데이터셋 manifest 조회."""
from __future__ import annotations

from ai.dataset import RunSplit, SplitPlan, register_dataset
from fms_server.dataset_catalog import DatasetCatalog


def test_catalog_reports_runs_seeds_samples_and_features(tmp_path):
    dataset = tmp_path / "v1"
    dataset.mkdir()
    (dataset / "battery.parquet").write_bytes(b"data")
    plan = SplitPlan((RunSplit("run-1", 101, "train"), RunSplit("run-2", 102, "val")), ())
    register_dataset(
        dataset, version="v1", plan=plan, files=["battery.parquet"], feature_version="1",
        commit="abc", tables={"battery": {"samples": 20, "features": ["soc_now", "plan_dist_m"]}},
    )

    item = DatasetCatalog(tmp_path).get("v1")

    assert item["valid"]
    assert item["split_counts"] == {"train": 1, "val": 1}
    assert item["seeds"] == {"train": [101], "val": [102]}
    assert item["tables"]["battery"]["samples"] == 20
    assert item["tables"]["battery"]["features"] == ["soc_now", "plan_dist_m"]
