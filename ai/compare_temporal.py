"""AIS-10 LSTM과 T-GCN을 같은 split에서 학습·비교한다."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any, Mapping

from ai.train_congestion_temporal import train


def compare_cards(lstm: Mapping[str, Any], tgcn: Mapping[str, Any]) -> dict[str, Any]:
    candidates = {"lstm": lstm, "tgcn": tgcn}
    scores: dict[str, float] = {}
    baselines: dict[str, float] = {}
    for name, card in candidates.items():
        try:
            score = float(card["metrics"]["val_mae"])
            baseline = float(card["metrics"]["val_baseline_mae"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{name} 모델 카드에 검증 MAE가 없습니다") from exc
        if not math.isfinite(score) or not math.isfinite(baseline):
            raise ValueError(f"{name} 검증 MAE는 유한해야 합니다")
        scores[name], baselines[name] = score, baseline
    selected = min(scores, key=lambda name: (scores[name], name))
    return {
        "selected": selected,
        "candidate_val_mae": scores,
        "baseline_val_mae": baselines[selected],
        "selected_improvement": (
            1.0 - scores[selected] / baselines[selected]
            if baselines[selected] else 0.0
        ),
        "auto_activated": False,
        "activation_note": "평가 seed 검증과 관리자 채택 뒤에만 활성화합니다.",
    }


def compare(
    data_dir: str,
    map_id: str,
    out_dir: str,
    *,
    seed: int = 0,
    commit: str = "unknown",
    window: int = 15,
    hidden: int = 32,
    epochs: int = 50,
    patience: int = 5,
) -> dict[str, Any]:
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    common = {
        "seed": seed, "commit": commit, "window": window, "hidden": hidden,
        "epochs": epochs, "patience": patience,
    }
    lstm = train(data_dir, map_id, str(target / "lstm"), algorithm="lstm", **common)
    tgcn = train(data_dir, map_id, str(target / "tgcn"), algorithm="tgcn", **common)
    result = {
        "map_id": map_id, "seed": seed, "window": window,
        **compare_cards(lstm, tgcn),
    }
    (target / "comparison.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="LSTM/T-GCN 혼잡 모델 비교")
    parser.add_argument("--data", required=True)
    parser.add_argument("--map", required=True, dest="map_id")
    parser.add_argument("--out", required=True)
    parser.add_argument("--window", type=int, default=15)
    parser.add_argument("--hidden", type=int, default=32)
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--patience", type=int, default=5)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--commit", default="unknown")
    args = parser.parse_args()
    result = compare(
        args.data, args.map_id, args.out, seed=args.seed, commit=args.commit,
        window=args.window, hidden=args.hidden, epochs=args.epochs, patience=args.patience,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
