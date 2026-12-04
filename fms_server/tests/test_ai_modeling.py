"""AI 특징 순서·시퀀스·임계값 계약."""
from __future__ import annotations

import pytest

from ai.modeling import ANOMALY_FEATURES, anomaly_sequences, choose_threshold


def test_anomaly_six_windows_make_54_features():
    rows = []
    for index in range(7):
        rows.append({
            "run_id": "r1", "robot_id": "AMR-001", "t_end": index,
            "v_mean": index, "v_cmd_ratio": 1, "disp_m": 1,
            "released_ahead": 1, "waiting": 0, "stop_s": 0,
            "soc_slope": -0.1, "pose_jump": 0, "loc_score": 1,
            "is_fault": 0, "fault_type": None, "stall_rule": 0,
        })

    matrix, metadata = anomaly_sequences(rows)

    assert len(matrix) == 2 and len(matrix[0]) == 54 == len(ANOMALY_FEATURES)
    assert metadata[-1]["t_end"] == 6


def test_threshold_respects_five_percent_normal_window_limit():
    errors = [float(value) for value in range(100)]
    threshold = choose_threshold(errors, max_fpr=0.05)

    assert threshold == 94
    assert sum(value > threshold for value in errors) / len(errors) == pytest.approx(0.05)
