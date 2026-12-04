import json

from ai.experiment_report import build_report


def test_builds_complete_tables_paired_tests_and_svg(tmp_path):
    source = tmp_path / "metrics.jsonl"
    rows = []
    for condition in range(1, 6):
        for robots in (2, 5, 10, 20):
            for seed in (901, 902, 903):
                baseline = 100 + condition * 5 + robots + seed % 3
                rows.append({"condition": condition, "robots": robots, "seed": seed,
                             "policy": "rule", "duration_s": baseline})
                rows.append({"condition": condition, "robots": robots, "seed": seed,
                             "policy": "ai", "duration_s": baseline - 10})
    source.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    result = build_report(source, tmp_path / "report")

    assert len(result["summary"]) == 40
    assert len(result["paired_tests"]) == 20
    assert result["paired_tests"][0]["metrics"]["duration_s"]["mean_difference"] == -10
    assert (tmp_path / "report" / "duration_s.svg").is_file()
    assert "평균±표준편차" in (tmp_path / "report" / "report.md").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "report" / "summary.json").read_text())["metrics"] == ["duration_s"]
