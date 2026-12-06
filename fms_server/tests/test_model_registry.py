"""AIS-16·20·21 model_card와 모델 활성화·롤백."""
from __future__ import annotations

from ai.model_card import create_model_card, save_model_card
from fms_server.model_registry import ModelRegistry


def _model(root, name, *, accepted=True, version="v1", mae=4.0):
    card = create_model_card(
        name=name, kind="congestion", map_id="floor-1", version=version,
        features=["queue_len"], metrics={"mae": mae}, dataset_version="v1",
        dataset_sha256="a" * 64, seeds={"train_seeds": [101], "val_seeds": [102]},
        params={"max_iter": 100}, commit="abc1234", accepted=accepted,
    )
    path = root / "congestion" / name
    save_model_card(path / "model_card.json", card)
    (path / "model.joblib").write_bytes(b"model")
    return f"congestion/{name}"


def test_scan_activate_and_rollback(tmp_path):
    first = _model(tmp_path, "floor-v1", version="v1")
    second = _model(tmp_path, "floor-v2", version="v2")
    registry = ModelRegistry(tmp_path)

    assert len(registry.list()) == 2
    registry.activate(first)
    assert registry.active("congestion", map_id="floor-1")["id"] == first
    registry.activate(second)
    assert registry.active("congestion", map_id="floor-1")["id"] == second
    rolled_back = registry.rollback("congestion", map_id="floor-1")
    assert rolled_back["id"] == first and rolled_back["active"]


def test_unaccepted_model_cannot_be_activated(tmp_path):
    model_id = _model(tmp_path, "candidate", accepted=False)
    registry = ModelRegistry(tmp_path)
    try:
        registry.activate(model_id)
    except ValueError as exc:
        assert "채택되지 않은" in str(exc)
    else:
        raise AssertionError("unaccepted model was activated")


def test_scan_ignores_card_without_model_file(tmp_path):
    path = tmp_path / "congestion" / "incomplete"
    card = create_model_card(
        name="incomplete", kind="congestion", map_id="floor-1", version="v1",
        features=["queue_len"], metrics={"mae": 4.0}, dataset_version="v1",
        dataset_sha256="a" * 64, seeds={"train_seeds": [101], "val_seeds": [102]},
        params={}, commit="abc1234", accepted=True,
    )
    save_model_card(path / "model_card.json", card)

    assert ModelRegistry(tmp_path).list() == []


def test_compare_reports_best_metric_dataset_and_params(tmp_path):
    first = _model(tmp_path, "floor-v1", version="v1", mae=5.0)
    second = _model(tmp_path, "floor-v2", version="v2", mae=3.0)
    registry = ModelRegistry(tmp_path)
    registry.activate(second)

    result = registry.compare("congestion", map_id="floor-1")

    assert result["count"] == 2 and result["metrics"] == ["mae"]
    assert result["best_by_metric"]["mae"] == {
        "model_id": second, "value": 3.0, "lower_is_better": True,
    }
    assert next(item for item in result["models"] if item["id"] == first)["dataset"]["version"] == "v1"
    active = next(item for item in result["models"] if item["id"] == second)
    assert active["active"] is True and active["artifact"] == "joblib"


def test_torchscript_candidate_is_listed_but_cannot_be_activated(tmp_path):
    path = tmp_path / "congestion" / "lstm-v1"
    card = create_model_card(
        name="lstm-v1", kind="congestion", map_id="floor-1", version="v1",
        features=["entries_1m"], metrics={"val_mae": 2.0}, dataset_version="v1",
        dataset_sha256="a" * 64, seeds={"train_seeds": [101], "val_seeds": [102]},
        params={"algorithm": "lstm"}, commit="abc1234", accepted=True,
    )
    save_model_card(path / "model_card.json", card)
    (path / "model.pt").write_bytes(b"torchscript")
    registry = ModelRegistry(tmp_path)

    model = registry.get("congestion/lstm-v1")
    assert model["artifact"] == "torchscript" and model["active"] is False
    try:
        registry.activate("congestion/lstm-v1")
    except ValueError as exc:
        assert "TorchScript" in str(exc)
    else:
        raise AssertionError("TorchScript comparison model was activated")
