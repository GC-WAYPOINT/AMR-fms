"""epoch 단위로 재개할 수 있는 학습 루프 (AIS-17, 설계서 2.3 · UC 대안 흐름 ③a).

Spot VM 은 언제든 선점되므로 학습 스크립트는 매 epoch 끝에 체크포인트를 남기고, 다시 켜면 `--resume`
으로 마지막 체크포인트 다음 epoch 부터 같은 학습 실행을 잇는다. 세 PyTorch 학습(LSTM·T-GCN 혼잡,
LSTM-AE 이상 탐지)이 같은 조기 종료 루프를 쓰므로 여기에 모았다.

- 체크포인트 = `CheckpointStore` (latest.json + epoch-NNNNN.bin). payload 는 torch.save 한 모델·옵티마이저·
  최고 상태·RNG 상태, state 는 {run_key, best_loss, stale, completed, stopped}.
- run_key: 데이터 경로·하이퍼파라미터 등 "같은 학습 실행"을 가리키는 문자열. 다른 실행의 체크포인트로
  잘못 이어지지 않게 다르면 거부한다.
- resume=False 인데 체크포인트가 이미 있으면 덮어쓰지 않고 거부한다 (다른 디렉터리를 주거나 --resume).
- 체크포인트 디렉터리를 주지 않으면 지금까지처럼 저장 없이 학습한다.
"""
from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Callable, Optional

import torch
from torch import nn

from ai.checkpoint import CheckpointError, CheckpointStore


def checkpoint_store(directory: Optional[str], name: str) -> Optional[CheckpointStore]:
    """--checkpoint-dir (없으면 환경변수 CHECKPOINT_DIR) 아래 학습별 하위 폴더. 둘 다 없으면 None."""
    root = directory or os.environ.get("CHECKPOINT_DIR")
    return CheckpointStore(Path(root) / name) if root else None


def resume_default() -> bool:
    """학습 VM 시작 스크립트는 AMR_RESUME=1 로 실행한다 (선점 뒤 다시 켜면 자동으로 잇는다)."""
    return os.environ.get("AMR_RESUME", "") == "1"


def fit_epochs(model: nn.Module, optimizer: torch.optim.Optimizer, step: Callable[[], float], *,
               epochs: int, patience: int, store: Optional[CheckpointStore] = None, run_key: str = "",
               resume: bool = False, log: Callable[[str], None] = print) -> tuple[nn.Module, int]:
    """step() 은 한 epoch 학습 후 검증 손실을 돌려준다. 조기 종료 뒤 최고 상태로 되돌려 (model, 완료 epoch 수)."""
    best_loss, best_state, stale, completed, start = float("inf"), None, 0, 0, 0
    if store is not None:
        latest = store.latest()
        if latest is not None:
            if not resume:
                raise CheckpointError(f"체크포인트가 이미 있다: {store.directory} — 이어서 하려면 --resume, 새로 하려면 다른 디렉터리")
            if latest["state"].get("run_key") != run_key:
                raise CheckpointError("체크포인트가 다른 학습 실행(데이터·설정)의 것이다 — 다른 디렉터리를 쓰세요")
            saved = torch.load(io.BytesIO((store.directory / latest["payload"]).read_bytes()), weights_only=False)
            model.load_state_dict(saved["model"])
            optimizer.load_state_dict(saved["optimizer"])
            torch.set_rng_state(saved["rng"])
            best_state, best_loss = saved["best_state"], latest["state"]["best_loss"]
            stale, completed = latest["state"]["stale"], latest["state"]["completed"]
            start = latest["epoch"] + 1
            log(f"체크포인트에서 재개: epoch {start} 부터 (완료 {completed}, 최고 검증 손실 {best_loss:.6g})")
            if latest["state"].get("stopped"):
                start = epochs   # 조기 종료로 이미 끝난 실행 — 학습을 다시 돌지 않고 결과만 만든다
    for epoch in range(start, epochs):
        val_loss = step()
        completed = epoch + 1
        stopped = False
        if val_loss + 1e-8 < best_loss:
            best_loss = val_loss
            best_state = {name: value.detach().clone() for name, value in model.state_dict().items()}
            stale = 0
        else:
            stale += 1
            stopped = stale >= patience
        if store is not None:
            buf = io.BytesIO()
            torch.save({"model": model.state_dict(), "optimizer": optimizer.state_dict(), "best_state": best_state,
                        "rng": torch.get_rng_state()}, buf)
            store.save(epoch, {"run_key": run_key, "best_loss": best_loss, "stale": stale, "completed": completed,
                               "stopped": stopped}, payload=buf.getvalue())
        if stopped:
            break
    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()
    return model, completed
