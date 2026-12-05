"""선점형 학습 인스턴스에서 epoch 단위 재개를 위한 체크포인트."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping


class CheckpointError(ValueError):
    pass


class CheckpointStore:
    """메타 JSON과 선택적인 모델 payload를 원자적으로 저장한다."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.latest_path = self.directory / "latest.json"

    def save(self, epoch: int, state: Mapping[str, Any], *, payload: bytes | None = None) -> Mapping[str, Any]:
        if epoch < 0:
            raise CheckpointError("epoch는 0 이상이어야 합니다")
        payload_name = None
        payload_sha256 = None
        if payload is not None:
            payload_name = f"epoch-{epoch:05d}.bin"
            payload_path = self.directory / payload_name
            self._atomic_write(payload_path, payload)
            payload_sha256 = hashlib.sha256(payload).hexdigest()
        record = {
            "epoch": epoch,
            "state": dict(state),
            "payload": payload_name,
            "payload_sha256": payload_sha256,
        }
        encoded = (json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        self._atomic_write(self.directory / f"epoch-{epoch:05d}.json", encoded)
        self._atomic_write(self.latest_path, encoded)
        return record

    def latest(self) -> Mapping[str, Any] | None:
        if not self.latest_path.exists():
            return None
        try:
            record = json.loads(self.latest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CheckpointError("latest.json이 손상되었습니다") from exc
        if not isinstance(record, dict) or not isinstance(record.get("epoch"), int):
            raise CheckpointError("latest.json 형식이 올바르지 않습니다")
        payload_name = record.get("payload")
        if payload_name is not None:
            payload_path = self.directory / str(payload_name)
            if payload_path.parent != self.directory or not payload_path.is_file():
                raise CheckpointError("체크포인트 payload가 없습니다")
            actual = hashlib.sha256(payload_path.read_bytes()).hexdigest()
            if actual != record.get("payload_sha256"):
                raise CheckpointError("체크포인트 payload 해시가 다릅니다")
        return record

    def next_epoch(self) -> int:
        latest = self.latest()
        return 0 if latest is None else int(latest["epoch"]) + 1

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
