"""NFR-10 핵심 모듈별 커버리지 게이트 시험."""
from __future__ import annotations

import json

import pytest

from scripts.check_core_coverage import CORE_MODULES, check, core_percentages


def _report(percentages, *, section="summary"):
    return {
        "files": {
            name: {section: {"percent_covered": percentages.get(name, 90.0)}}
            for name in CORE_MODULES
        },
    }


def test_core_percentages_requires_every_core_module():
    report = _report({})
    report["files"].pop(CORE_MODULES[-1])

    with pytest.raises(ValueError, match="핵심 모듈"):
        core_percentages(report)


def test_check_rejects_one_module_below_threshold(tmp_path):
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps(_report({CORE_MODULES[0]: 79.99})), encoding="utf-8")

    with pytest.raises(SystemExit, match="79.99%"):
        check(report, 80.0)


def test_check_accepts_each_module_at_threshold(tmp_path):
    report = tmp_path / "coverage.json"
    report.write_text(
        json.dumps(_report({name: 80.0 for name in CORE_MODULES})),
        encoding="utf-8",
    )

    assert set(check(report, 80.0)) == set(CORE_MODULES)


def test_core_percentages_accepts_legacy_totals_section():
    percentages = core_percentages(_report({}, section="totals"))

    assert all(value == 90.0 for value in percentages.values())
