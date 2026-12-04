"""실험 지표 JSONL/CSV를 조건·로봇 수별 표, 대응검정, SVG로 만든다."""
from __future__ import annotations

import argparse
import csv
from html import escape
import json
import math
from pathlib import Path
import statistics
from typing import Any, Iterable, Mapping


CONDITIONS = (1, 2, 3, 4, 5)
ROBOT_COUNTS = (2, 5, 10, 20)
KEYS = {"condition", "robots", "seed", "policy"}


class ExperimentReportError(ValueError):
    pass


def _number(value: Any, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ExperimentReportError(f"{field} 값이 숫자가 아닙니다: {value!r}") from exc
    if not math.isfinite(result):
        raise ExperimentReportError(f"{field} 값은 유한해야 합니다")
    return result


def read_rows(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path)
    if source.suffix.lower() == ".csv":
        with source.open(encoding="utf-8", newline="") as stream:
            rows = [dict(row) for row in csv.DictReader(stream)]
    else:
        rows = []
        for line_number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ExperimentReportError(f"{source.name}:{line_number} JSON 오류") from exc
            if not isinstance(row, dict):
                raise ExperimentReportError(f"{source.name}:{line_number} 행은 객체여야 합니다")
            rows.append(row)
    if not rows:
        raise ExperimentReportError("실험 지표가 비어 있습니다")
    return rows


def _normalize(rows: Iterable[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    normalized = []
    metrics: set[str] | None = None
    seen = set()
    for index, row in enumerate(rows):
        missing = KEYS - set(row)
        if missing:
            raise ExperimentReportError(f"행 {index} 필수 필드 누락: {sorted(missing)[0]}")
        condition, robots, seed, policy = int(row["condition"]), int(row["robots"]), int(row["seed"]), str(row["policy"])
        if condition not in CONDITIONS or robots not in ROBOT_COUNTS or not policy:
            raise ExperimentReportError(f"행 {index} 조건·로봇 수·정책 값이 범위를 벗어났습니다")
        key = (condition, robots, seed, policy)
        if key in seen:
            raise ExperimentReportError(f"중복 실험 행: {key}")
        seen.add(key)
        current_metrics = set(row) - KEYS
        metrics = current_metrics if metrics is None else metrics & current_metrics
        normalized.append({
            "condition": condition, "robots": robots, "seed": seed, "policy": policy,
            **{name: _number(value, name) for name, value in row.items() if name not in KEYS},
        })
    metric_names = sorted(metrics or ())
    if not metric_names:
        raise ExperimentReportError("비교할 숫자 지표가 없습니다")
    return normalized, metric_names


def _summary(rows: list[dict[str, Any]], metrics: list[str]) -> list[dict[str, Any]]:
    grouped: dict[tuple[int, int, str], list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault((row["condition"], row["robots"], row["policy"]), []).append(row)
    result = []
    for (condition, robots, policy), items in sorted(grouped.items()):
        values = {}
        for metric in metrics:
            samples = [row[metric] for row in items]
            values[metric] = {
                "mean": statistics.fmean(samples),
                "std": statistics.stdev(samples) if len(samples) > 1 else 0.0,
                "n": len(samples),
            }
        result.append({"condition": condition, "robots": robots, "policy": policy, "metrics": values})
    return result


def _paired(rows: list[dict[str, Any]], metrics: list[str], baseline: str, candidate: str) -> list[dict[str, Any]]:
    from scipy.stats import ttest_rel

    indexed = {(row["condition"], row["robots"], row["seed"], row["policy"]): row for row in rows}
    result = []
    for condition in CONDITIONS:
        for robots in ROBOT_COUNTS:
            base_seeds = {key[2] for key in indexed if key[0] == condition and key[1] == robots and key[3] == baseline}
            candidate_seeds = {key[2] for key in indexed if key[0] == condition and key[1] == robots and key[3] == candidate}
            seeds = sorted(base_seeds & candidate_seeds)
            if not seeds:
                raise ExperimentReportError(
                    f"조건 {condition}, 로봇 {robots}대의 {baseline}/{candidate} 대응 seed가 없습니다")
            values = {}
            for metric in metrics:
                before = [indexed[(condition, robots, seed, baseline)][metric] for seed in seeds]
                after = [indexed[(condition, robots, seed, candidate)][metric] for seed in seeds]
                differences = [new - old for old, new in zip(before, after)]
                if len(seeds) < 2 or all(abs(value - differences[0]) < 1e-12 for value in differences):
                    pvalue = 1.0 if all(abs(value) < 1e-12 for value in differences) else 0.0
                else:
                    pvalue = float(ttest_rel(after, before).pvalue)
                values[metric] = {
                    "baseline_mean": statistics.fmean(before),
                    "candidate_mean": statistics.fmean(after),
                    "mean_difference": statistics.fmean(differences),
                    "pvalue": pvalue, "n": len(seeds),
                }
            result.append({"condition": condition, "robots": robots, "metrics": values})
    return result


def _svg(metric: str, summary: list[dict[str, Any]], baseline: str, candidate: str) -> str:
    width, height = 960, 520
    margin = {"left": 70, "right": 180, "top": 45, "bottom": 55}
    plot_w, plot_h = width - margin["left"] - margin["right"], height - margin["top"] - margin["bottom"]
    values = [row["metrics"][metric]["mean"] for row in summary]
    lo, hi = min(values), max(values)
    if hi <= lo:
        hi = lo + 1.0
    x = {count: margin["left"] + index * plot_w / (len(ROBOT_COUNTS) - 1)
         for index, count in enumerate(ROBOT_COUNTS)}
    y = lambda value: margin["top"] + (hi - value) / (hi - lo) * plot_h
    colors = ("#1565c0", "#2e7d32", "#ef6c00", "#6a1b9a", "#c62828")
    lookup = {(row["condition"], row["robots"], row["policy"]): row for row in summary}
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             f'<text x="{width/2}" y="25" text-anchor="middle" font-size="18">{escape(metric)}</text>']
    for tick in range(6):
        value = lo + (hi - lo) * tick / 5
        py = y(value)
        lines.append(f'<line x1="{margin["left"]}" y1="{py:.1f}" x2="{margin["left"]+plot_w}" y2="{py:.1f}" stroke="#ddd"/>')
        lines.append(f'<text x="{margin["left"]-8}" y="{py+4:.1f}" text-anchor="end" font-size="11">{value:.2f}</text>')
    for count, px in x.items():
        lines.append(f'<text x="{px:.1f}" y="{height-25}" text-anchor="middle" font-size="12">{count}대</text>')
    for index, condition in enumerate(CONDITIONS):
        color = colors[index]
        for policy, dash in ((baseline, "7 5"), (candidate, "")):
            points = " ".join(
                f'{x[count]:.1f},{y(lookup[(condition, count, policy)]["metrics"][metric]["mean"]):.1f}'
                for count in ROBOT_COUNTS)
            dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
            lines.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2"{dash_attr}/>')
        ly = margin["top"] + index * 22
        lines.append(f'<line x1="{width-165}" y1="{ly}" x2="{width-140}" y2="{ly}" stroke="{color}" stroke-width="3"/>')
        lines.append(f'<text x="{width-132}" y="{ly+4}" font-size="12">조건 {condition}</text>')
    lines.append(f'<text x="{width-165}" y="{height-55}" font-size="11">점선: {escape(baseline)}</text>')
    lines.append(f'<text x="{width-165}" y="{height-38}" font-size="11">실선: {escape(candidate)}</text>')
    lines.append('</svg>')
    return "\n".join(lines) + "\n"


def build_report(input_path: str | Path, out_dir: str | Path, *, baseline: str = "rule",
                 candidate: str = "ai") -> dict[str, Any]:
    rows, metrics = _normalize(read_rows(input_path))
    policies = {row["policy"] for row in rows}
    if baseline not in policies or candidate not in policies:
        raise ExperimentReportError("baseline과 candidate 정책 데이터가 모두 필요합니다")
    expected = {(condition, robots, policy) for condition in CONDITIONS for robots in ROBOT_COUNTS
                for policy in (baseline, candidate)}
    present = {(row["condition"], row["robots"], row["policy"]) for row in rows}
    missing = sorted(expected - present)
    if missing:
        raise ExperimentReportError(f"조건×로봇 수×정책 조합 누락: {missing[0]}")
    summary = _summary(rows, metrics)
    paired = _paired(rows, metrics, baseline, candidate)
    result = {"baseline": baseline, "candidate": candidate, "metrics": metrics,
              "summary": summary, "paired_tests": paired}
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    (target / "summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for metric in metrics:
        (target / f"{metric}.svg").write_text(_svg(metric, summary, baseline, candidate), encoding="utf-8")
    markdown = ["# 실험 결과 자동 보고서", "", f"비교: `{baseline}` → `{candidate}`", ""]
    for metric in metrics:
        markdown.extend([f"## {metric}", "", f"![{metric}]({metric}.svg)", "",
                         "| 조건 | 로봇 | 기준 평균±표준편차 | 후보 평균±표준편차 | 차이 | p값 |",
                         "|---:|---:|---:|---:|---:|---:|"])
        group = {(row["condition"], row["robots"], row["policy"]): row for row in summary}
        tests = {(row["condition"], row["robots"]): row for row in paired}
        for condition in CONDITIONS:
            for robots in ROBOT_COUNTS:
                base = group[(condition, robots, baseline)]["metrics"][metric]
                cand = group[(condition, robots, candidate)]["metrics"][metric]
                test = tests[(condition, robots)]["metrics"][metric]
                markdown.append(
                    f"| {condition} | {robots} | {base['mean']:.3f}±{base['std']:.3f} | "
                    f"{cand['mean']:.3f}±{cand['std']:.3f} | {test['mean_difference']:.3f} | "
                    f"{test['pvalue']:.6g} |")
        markdown.append("")
    (target / "report.md").write_text("\n".join(markdown) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="조건·로봇 수별 실험 결과 보고서 생성")
    parser.add_argument("--input", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--baseline", default="rule")
    parser.add_argument("--candidate", default="ai")
    args = parser.parse_args()
    build_report(args.input, args.out, baseline=args.baseline, candidate=args.candidate)


if __name__ == "__main__":
    main()
