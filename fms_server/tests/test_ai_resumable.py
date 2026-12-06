"""AIS-17 선점 재개: 중간에 끊긴 학습을 체크포인트로 이으면 끊기지 않은 학습과 같은 결과가 된다."""
from __future__ import annotations

import pytest
import torch
from torch import nn

from ai.checkpoint import CheckpointError, CheckpointStore
from ai.resumable import fit_epochs


class Preempted(Exception):
    pass


def make(seed=0):
    torch.manual_seed(seed)
    model = nn.Linear(3, 1)
    opt = torch.optim.Adam(model.parameters(), lr=0.05)
    x, y = torch.randn(32, 3), torch.randn(32, 1)
    return model, opt, x, y


def stepper(model, opt, x, y, stop_after=None):
    calls = {"n": 0}

    def step():
        calls["n"] += 1
        if stop_after is not None and calls["n"] > stop_after:
            raise Preempted
        model.train()
        opt.zero_grad()
        loss = nn.functional.mse_loss(model(x + 0.01 * torch.randn_like(x)), y)   # RNG 를 써서 복원도 확인
        loss.backward()
        opt.step()
        with torch.no_grad():
            return float(nn.functional.mse_loss(model(x), y))
    return step


def test_resume_after_preemption_matches_uninterrupted(tmp_path):
    model, opt, x, y = make()
    full, done = fit_epochs(model, opt, stepper(model, opt, x, y), epochs=8, patience=100,
                            store=CheckpointStore(tmp_path / "a"), run_key="k", log=lambda _: None)
    model2, opt2, x2, y2 = make()
    store = CheckpointStore(tmp_path / "b")
    with pytest.raises(Preempted):
        fit_epochs(model2, opt2, stepper(model2, opt2, x2, y2, stop_after=3), epochs=8, patience=100,
                   store=store, run_key="k", log=lambda _: None)
    assert store.next_epoch() == 3
    model3, opt3, x3, y3 = make(seed=99)                     # 새 프로세스: 초기값이 달라도 체크포인트로 덮는다
    x3, y3 = x2, y2
    resumed, done3 = fit_epochs(model3, opt3, stepper(model3, opt3, x3, y3), epochs=8, patience=100,
                                store=store, run_key="k", resume=True, log=lambda _: None)
    assert done3 == done == 8
    for a, b in zip(full.state_dict().values(), resumed.state_dict().values()):
        assert torch.allclose(a, b)


def test_refuses_foreign_or_unrequested_checkpoint(tmp_path):
    model, opt, x, y = make()
    store = CheckpointStore(tmp_path / "c")
    fit_epochs(model, opt, stepper(model, opt, x, y), epochs=2, patience=100, store=store, run_key="k", log=lambda _: None)
    with pytest.raises(CheckpointError, match="--resume"):
        fit_epochs(model, opt, stepper(model, opt, x, y), epochs=2, patience=100, store=store, run_key="k")
    with pytest.raises(CheckpointError, match="다른 학습 실행"):
        fit_epochs(model, opt, stepper(model, opt, x, y), epochs=2, patience=100, store=store, run_key="other",
                   resume=True)


def test_early_stopped_run_is_not_retrained(tmp_path):
    model, opt, x, y = make()
    store = CheckpointStore(tmp_path / "d")
    losses = iter([1.0, 2.0, 3.0, 4.0])
    _, done = fit_epochs(model, opt, lambda: next(losses), epochs=10, patience=2, store=store, run_key="k",
                         log=lambda _: None)
    assert done == 3 and store.latest()["state"]["stopped"] is True
    _, again = fit_epochs(model, opt, lambda: pytest.fail("다시 학습하면 안 된다"), epochs=10, patience=2,
                          store=store, run_key="k", resume=True, log=lambda _: None)
    assert again == 3


def test_trainer_cli_writes_checkpoints(tmp_path, monkeypatch):
    from fms_server.tests.test_ai_temporal import _row  # noqa: F401  같은 데이터 모양
    import json
    import pandas as pd
    from ai.train_congestion_temporal import train
    data = tmp_path / "data"
    data.mkdir()
    (data / "manifest.json").write_text(json.dumps({"version": "v", "sha256": "c" * 64, "runs": [
        {"run_id": "train-run", "seed": 1, "split": "train"}, {"run_id": "val-run", "seed": 2, "split": "val"}]}))
    pd.DataFrame([*(_row(i, "train") for i in range(28)), *(_row(i, "val") for i in range(22))]).to_parquet(
        data / "congestion.parquet")
    monkeypatch.setenv("CHECKPOINT_DIR", str(tmp_path / "ck"))
    train(str(data), "map-1", str(tmp_path / "out"), window=5, hidden=8, epochs=3, patience=5)
    assert (tmp_path / "ck" / "congestion-lstm-map-1" / "latest.json").is_file()
    with pytest.raises(CheckpointError):
        train(str(data), "map-1", str(tmp_path / "out2"), window=5, hidden=8, epochs=3, patience=5)
    card = train(str(data), "map-1", str(tmp_path / "out3"), window=5, hidden=8, epochs=3, patience=5, resume=True)
    assert card["params"]["completed_epochs"] == 3
