"""학습 모델의 재현성과 채택 결과를 기록하는 model_card 계약."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping


KINDS = {"congestion", "battery", "anomaly"}


class ModelCardError(ValueError):
    pass


def validate_model_card(card: Mapping[str, Any]) -> dict[str, Any]:
    required = ("name", "kind", "version", "features", "metrics", "dataset", "params", "commit", "accepted")
    missing = [key for key in required if key not in card]
    if missing:
        raise ModelCardError(f"model_card 필수 필드가 없습니다: {','.join(missing)}")
    if card["kind"] not in KINDS:
        raise ModelCardError(f"알 수 없는 모델 종류입니다: {card['kind']}")
    if not isinstance(card["features"], list) or not all(isinstance(value, str) for value in card["features"]):
        raise ModelCardError("features는 문자열 배열이어야 합니다")
    if not isinstance(card["accepted"], bool):
        raise ModelCardError("accepted는 bool이어야 합니다")
    dataset = card["dataset"]
    if not isinstance(dataset, Mapping) or len(str(dataset.get("sha256", ""))) != 64:
        raise ModelCardError("dataset.sha256은 64자리여야 합니다")
    for key in ("metrics", "params"):
        if not isinstance(card[key], Mapping):
            raise ModelCardError(f"{key}는 객체여야 합니다")
    return dict(card)


def create_model_card(
    *,
    name: str,
    kind: str,
    version: str,
    features: list[str],
    metrics: Mapping[str, Any],
    dataset_version: str,
    dataset_sha256: str,
    seeds: Mapping[str, list[int]],
    params: Mapping[str, Any],
    commit: str,
    accepted: bool = False,
    map_id: str | None = None,
    scaler: Mapping[str, Any] | None = None,
    threshold: float | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    card = {
        "name": name,
        "kind": kind,
        "map_id": map_id,
        "version": version,
        "features": list(features),
        "scaler": dict(scaler or {}),
        "threshold": threshold,
        "metrics": dict(metrics),
        "dataset": {"version": dataset_version, "sha256": dataset_sha256, **dict(seeds)},
        "params": dict(params),
        "created_at": created_at or datetime.now(timezone.utc).isoformat(),
        "commit": commit,
        "accepted": accepted,
    }
    return validate_model_card(card)


def load_model_card(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise ModelCardError(f"model_card를 읽을 수 없습니다: {path}") from exc
    if not isinstance(value, dict):
        raise ModelCardError("model_card 최상위 값은 객체여야 합니다")
    return validate_model_card(value)


def save_model_card(path: str | Path, card: Mapping[str, Any]) -> None:
    validated = validate_model_card(card)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(validated, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
