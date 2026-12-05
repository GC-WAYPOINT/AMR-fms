"""AIS-17 epoch 체크포인트 저장·재개."""
from __future__ import annotations

import pytest

from ai.checkpoint import CheckpointError, CheckpointStore


def test_checkpoint_resumes_from_next_epoch_and_verifies_payload(tmp_path):
    store = CheckpointStore(tmp_path)
    assert store.next_epoch() == 0

    store.save(3, {"best_loss": 0.25}, payload=b"model-weights")

    latest = store.latest()
    assert latest["epoch"] == 3
    assert latest["state"] == {"best_loss": 0.25}
    assert store.next_epoch() == 4
    assert (tmp_path / "epoch-00003.json").is_file()
    assert (tmp_path / "epoch-00003.bin").read_bytes() == b"model-weights"


def test_tampered_payload_is_rejected(tmp_path):
    store = CheckpointStore(tmp_path)
    store.save(1, {}, payload=b"original")
    (tmp_path / "epoch-00001.bin").write_bytes(b"tampered")

    with pytest.raises(CheckpointError, match="해시가 다릅니다"):
        store.latest()


def test_negative_epoch_is_rejected(tmp_path):
    with pytest.raises(CheckpointError, match="0 이상"):
        CheckpointStore(tmp_path).save(-1, {})
