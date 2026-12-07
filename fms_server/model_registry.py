"""파일 기반 AI 모델 등록·활성화·롤백."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import copy
from typing import Any

from ai.model_card import ModelCardError, load_model_card


class ModelRegistryError(ValueError):
    pass


class ModelNotFound(ModelRegistryError):
    pass


class ModelRegistry:
    def __init__(self, root: str | Path, *, events=None) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.events = events
        self._lock = threading.RLock()
        self._models: dict[str, dict[str, Any]] = {}
        self._state_path = self.root / "active.json"
        self._active, self._history = self._load_state()
        self.reload()

    def _load_state(self) -> tuple[dict[str, str], dict[str, list[str]]]:
        if not self._state_path.exists():
            return {}, {}
        try:
            value = json.loads(self._state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ModelRegistryError("models/active.json이 손상되었습니다") from exc
        return dict(value.get("active", {})), {
            key: list(items) for key, items in value.get("history", {}).items()
        }

    @staticmethod
    def _key(kind: str, map_id: str | None) -> str:
        return f"{kind}:{map_id or '*'}"

    def _save_state(self) -> None:
        value = {"active": self._active, "history": self._history}
        fd, temporary = tempfile.mkstemp(prefix=".active.", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._state_path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def reload(self) -> list[dict[str, Any]]:
        models: dict[str, dict[str, Any]] = {}
        for card_path in sorted(self.root.glob("*/*/model_card.json")):
            if (card_path.parent / "model.joblib").is_file():
                artifact = "joblib"
            elif (card_path.parent / "model.pt").is_file():
                artifact = "torchscript"
            else:
                continue
            try:
                card = load_model_card(card_path)
            except ModelCardError:
                continue
            model_id = card_path.parent.relative_to(self.root).as_posix()
            models[model_id] = {
                **card, "id": model_id, "path": str(card_path.parent), "artifact": artifact,
            }
        with self._lock:
            self._models = models
            stale = [key for key, model_id in self._active.items() if model_id not in models]
            for key in stale:
                self._active.pop(key, None)
            grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}
            for model_id, model in models.items():
                if model.get("accepted") and model.get("artifact") == "joblib":
                    grouped.setdefault(self._key(model["kind"], model.get("map_id")), []).append((model_id, model))
            for key, candidates in grouped.items():
                if key not in self._active:
                    candidates.sort(key=lambda item: (str(item[1].get("created_at", "")), item[0]))
                    self._active[key] = candidates[-1][0]
            if stale or grouped:
                self._save_state()
        return self.list()

    def state_snapshot(self) -> tuple[dict[str, str], dict[str, list[str]]]:
        """API 변경 실패 때 활성 상태를 원자적으로 되돌리기 위한 복사본."""
        with self._lock:
            return copy.deepcopy(self._active), copy.deepcopy(self._history)

    def restore_state(self, snapshot: tuple[dict[str, str], dict[str, list[str]]]) -> None:
        with self._lock:
            self._active, self._history = copy.deepcopy(snapshot)
            self._save_state()

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            result = []
            for model_id, model in sorted(self._models.items()):
                key = self._key(model["kind"], model.get("map_id"))
                result.append({**model, "active": self._active.get(key) == model_id})
            return result

    def get(self, model_id: str) -> dict[str, Any]:
        with self._lock:
            model = self._models.get(model_id)
            if model is None:
                raise ModelNotFound(f"모델을 찾을 수 없습니다: {model_id}")
            key = self._key(model["kind"], model.get("map_id"))
            return {**model, "active": self._active.get(key) == model_id}

    def compare(self, kind: str, *, map_id: str | None = None) -> dict[str, Any]:
        """동일 용도의 모델 카드에서 데이터셋·파라미터·지표를 비교한다."""
        models = [model for model in self.list()
                  if model["kind"] == kind and (map_id is None or model.get("map_id") == map_id)]
        models.sort(key=lambda item: (str(item.get("created_at", "")), item["id"]), reverse=True)
        metric_names = sorted({name for model in models for name, value in model.get("metrics", {}).items()
                               if isinstance(value, (int, float)) and not isinstance(value, bool)})
        best_by_metric: dict[str, dict[str, Any]] = {}
        for metric in metric_names:
            values = [(model["id"], float(model["metrics"][metric])) for model in models
                      if isinstance(model.get("metrics", {}).get(metric), (int, float))]
            if not values:
                continue
            lower_is_better = any(token in metric.lower() for token in ("mae", "rmse", "loss", "error"))
            model_id, value = (min(values, key=lambda item: item[1]) if lower_is_better
                               else max(values, key=lambda item: item[1]))
            best_by_metric[metric] = {
                "model_id": model_id, "value": value, "lower_is_better": lower_is_better,
            }
        items = [{
            "id": model["id"], "version": model.get("version"),
            "map_id": model.get("map_id"), "created_at": model.get("created_at"),
            "active": model["active"], "accepted": model.get("accepted", False),
            "artifact": model.get("artifact"),
            "dataset": model.get("dataset", {}), "params": model.get("params", {}),
            "metrics": model.get("metrics", {}),
            "training_curve": model.get("metrics", {}).get("history", []),
            "commit": model.get("commit"),
        } for model in models]
        return {"kind": kind, "map_id": map_id, "metrics": metric_names,
                "best_by_metric": best_by_metric, "models": items, "count": len(items)}

    def activate(self, model_id: str) -> dict[str, Any]:
        with self._lock:
            model = self.get(model_id)
            if not model["accepted"]:
                raise ModelRegistryError("평가에서 채택되지 않은 모델은 활성화할 수 없습니다")
            if model.get("artifact") != "joblib":
                raise ModelRegistryError("비교용 TorchScript 모델은 현재 FMS 추론에 활성화할 수 없습니다")
            key = self._key(model["kind"], model.get("map_id"))
            previous = self._active.get(key)
            if previous and previous != model_id:
                history = self._history.setdefault(key, [])
                if not history or history[-1] != previous:
                    history.append(previous)
            self._active[key] = model_id
            self._save_state()
        if self.events is not None:
            self.events.record("ai.model_activated", kind=model["kind"], model_id=model_id, previous=previous)
        return self.get(model_id)

    def rollback(self, kind: str, *, map_id: str | None = None) -> dict[str, Any]:
        key = self._key(kind, map_id)
        with self._lock:
            history = self._history.get(key, [])
            while history:
                model_id = history.pop()
                if model_id in self._models and self._models[model_id]["accepted"]:
                    previous = self._active.get(key)
                    self._active[key] = model_id
                    self._save_state()
                    break
            else:
                raise ModelRegistryError("롤백할 이전 채택 모델이 없습니다")
        if self.events is not None:
            self.events.record("ai.model_rolled_back", kind=kind, model_id=model_id, previous=previous)
        return self.get(model_id)

    def active(self, kind: str, *, map_id: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            model_id = self._active.get(self._key(kind, map_id))
        return self.get(model_id) if model_id else None
