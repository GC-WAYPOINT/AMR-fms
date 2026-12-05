"""manifest 기반 학습 데이터셋 조회."""
from __future__ import annotations

from pathlib import Path

from ai.dataset import DatasetError, check_dataset


class DatasetCatalog:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def list(self) -> list[dict]:
        result = []
        if not self.root.exists():
            return result
        for manifest_path in sorted(self.root.glob("*/manifest.json")):
            try:
                manifest = check_dataset(manifest_path.parent)
                error = None
            except DatasetError as exc:
                manifest = {"version": manifest_path.parent.name}
                error = str(exc)
            runs = manifest.get("runs", [])
            splits: dict[str, int] = {}
            seeds: dict[str, list[int]] = {}
            for run in runs:
                split = str(run.get("split"))
                splits[split] = splits.get(split, 0) + 1
                seeds.setdefault(split, [])
                seed = int(run.get("seed"))
                if seed not in seeds[split]:
                    seeds[split].append(seed)
            result.append({
                "version": manifest.get("version", manifest_path.parent.name),
                "sha256": manifest.get("sha256"),
                "feature_version": manifest.get("feature_version"),
                "runs": runs,
                "excluded": manifest.get("excluded", []),
                "split_counts": splits,
                "seeds": seeds,
                "tables": manifest.get("tables", {}),
                "valid": error is None,
                "error": error,
            })
        return result

    def get(self, version: str) -> dict:
        for item in self.list():
            if item["version"] == version:
                return item
        raise DatasetError(f"데이터셋을 찾을 수 없습니다: {version}")
