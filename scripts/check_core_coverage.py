"""Fail when any NFR-10 core module is below the required coverage."""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
from typing import Any, Mapping


CORE_MODULES = (
    "fms_server/traffic.py",
    "fms_server/allocator.py",
    "fms_server/missions.py",
    "fms_server/inventory.py",
    "fms_server/planner.py",
    "fms_server/ai_adapter.py",
)


def _normalized_files(report: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    files = report.get("files")
    if not isinstance(files, Mapping):
        raise ValueError("coverage JSON에 files 객체가 없습니다")
    return {
        str(PurePosixPath(str(name).replace("\\", "/"))): details
        for name, details in files.items()
        if isinstance(details, Mapping)
    }


def core_percentages(report: Mapping[str, Any]) -> dict[str, float]:
    files = _normalized_files(report)
    result: dict[str, float] = {}
    for module in CORE_MODULES:
        details = files.get(module)
        if details is None:
            raise ValueError(f"coverage JSON에 핵심 모듈이 없습니다: {module}")
        summary = details.get("summary", details.get("totals"))
        if not isinstance(summary, Mapping) or "percent_covered" not in summary:
            raise ValueError(f"coverage 합계가 없습니다: {module}")
        result[module] = float(summary["percent_covered"])
    return result


def check(path: str | Path, minimum: float) -> dict[str, float]:
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    percentages = core_percentages(report)
    failed = {name: value for name, value in percentages.items() if value < minimum}
    for name, value in percentages.items():
        print(f"{name}: {value:.2f}%")
    if failed:
        summary = ", ".join(f"{name}={value:.2f}%" for name, value in failed.items())
        raise SystemExit(f"핵심 모듈 커버리지 {minimum:.2f}% 미달: {summary}")
    return percentages


def main() -> None:
    parser = argparse.ArgumentParser(description="NFR-10 핵심 모듈별 커버리지 검사")
    parser.add_argument("report", help="coverage.py JSON 보고서")
    parser.add_argument("--minimum", type=float, default=80.0)
    args = parser.parse_args()
    check(args.report, args.minimum)


if __name__ == "__main__":
    main()
