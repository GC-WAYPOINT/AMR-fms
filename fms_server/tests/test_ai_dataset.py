"""AIS-04 운행 기록 필터링·전처리."""
from __future__ import annotations

import json

import pytest

from ai.dataset import (
    DatasetError,
    MapBounds,
    RunSplit,
    SplitPlan,
    check_dataset,
    extract_anomaly_features,
    extract_battery_features,
    extract_congestion_features,
    plan_seed_splits,
    preprocess_run,
    register_dataset,
)


def _write_run(tmp_path, *, meta=None, events=(), states=()):
    run = tmp_path / "run-1"
    run.mkdir(parents=True)
    base = {"run_id": "run-1", "started_at": 100.0, "warmup_s": 60, "valid": True, "cpu_max": 70}
    (run / "meta.json").write_text(json.dumps(base | (meta or {})), encoding="utf-8")
    (run / "events.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in events), encoding="utf-8",
    )
    (run / "state.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in states), encoding="utf-8",
    )
    return run


def _state(recv_ts, header_id, *, robot="AMR-001", x=1.0, y=2.0, **extra):
    return {
        "recv_ts": recv_ts,
        "robot_id": robot,
        "header_id": header_id,
        "x": x,
        "y": y,
        **extra,
    }


def test_filters_warmup_and_sorts_by_contract_timestamp(tmp_path):
    run = _write_run(
        tmp_path,
        events=({"ts": 180, "kind": "late"}, {"ts": 150, "kind": "warmup"}, {"ts": 170, "kind": "first"}),
        states=(_state(180, 2), _state(159.9, 1), _state(170, 1)),
    )

    result = preprocess_run(run)

    assert [row["kind"] for row in result.events] == ["first", "late"]
    assert [row["recv_ts"] for row in result.states] == [170, 180]
    assert [row.reason for row in result.rejected].count("warmup") == 2


@pytest.mark.parametrize(
    ("meta", "reason"),
    [
        ({"valid": False, "invalid_reason": "robot_crash"}, "robot_crash"),
        ({"valid": True, "cpu_max": 90.1}, "cpu>90"),
    ],
)
def test_invalid_run_is_excluded_as_a_whole(tmp_path, meta, reason):
    result = preprocess_run(_write_run(tmp_path, meta=meta, events=({"ts": 200},)))

    assert not result.valid
    assert result.invalid_reason == reason
    assert result.events == () and result.states == ()
    assert result.rejected[0].reason == f"invalid_run:{reason}"


def test_missing_fields_are_separated_instead_of_silently_dropped(tmp_path):
    run = _write_run(
        tmp_path,
        events=({"kind": "missing-ts"}, {"ts": 170, "kind": "ok"}),
        states=(_state(170, 1), {"recv_ts": 171, "robot_id": "AMR-001", "header_id": 2, "x": 1}),
    )

    result = preprocess_run(run)

    assert len(result.events) == 1 and len(result.states) == 1
    assert {(row.source, row.reason) for row in result.missing} == {
        ("events.jsonl", "missing:ts"),
        ("state.jsonl", "missing:y"),
    }


def test_removes_out_of_bounds_and_header_id_regression_per_robot(tmp_path):
    run = _write_run(
        tmp_path,
        states=(
            _state(170, 5),
            _state(171, 4),
            _state(172, 1, robot="AMR-002"),
            _state(173, 6, x=11),
            _state(174, 6),
        ),
    )

    result = preprocess_run(run, bounds=MapBounds(0, 0, 10, 10))

    assert [(row["robot_id"], row["header_id"]) for row in result.states] == [
        ("AMR-001", 5), ("AMR-002", 1), ("AMR-001", 6),
    ]
    assert {row.reason for row in result.rejected} == {"header_id_regression", "out_of_bounds"}


def test_malformed_json_is_reported_and_other_rows_continue(tmp_path):
    run = _write_run(tmp_path, events=({"ts": 170},), states=(_state(170, 1),))
    with (run / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("{broken\n")

    result = preprocess_run(run)

    assert len(result.events) == 1
    assert any(row.source == "events.jsonl" and row.reason == "invalid_json" for row in result.rejected)


def test_missing_meta_is_an_explicit_error_or_invalid_run(tmp_path):
    with pytest.raises(DatasetError, match="meta.json이 없습니다"):
        preprocess_run(tmp_path / "absent")

    run = _write_run(tmp_path, meta={"started_at": None})
    result = preprocess_run(run)
    assert not result.valid
    assert result.invalid_reason == "missing_meta:started_at"


def test_extracts_battery_features_from_assignment_snapshot(tmp_path):
    snapshot = {
        "path_distances": [4.0, 6.5],
        "commands": [{"type": "PICK", "duration_s": 3}, {"type": "WAIT", "duration_s": 2}],
        "zones": ["z1", "z2"],
        "exp_wait_s": 8,
        "floors": 1,
    }
    run = _write_run(
        tmp_path,
        events=(
            {"ts": 170, "kind": "job.assigned", "job_id": "J1", "robot_id": "R1", "data": {"snapshot": snapshot}},
            {"ts": 190, "kind": "job.success", "job_id": "J1", "robot_id": "R1"},
        ),
        states=(
            _state(160, 1, robot="R1", battery=90, charging=False),
            _state(170, 2, robot="R1", battery=89, charging=False),
            _state(190, 3, robot="R1", battery=87, charging=False),
        ),
    )

    result = extract_battery_features(preprocess_run(run))

    assert result.rejected == ()
    sample = result.samples[0]
    assert sample.job_id == "J1" and sample.soc_now == 89 and sample.soc_end == 87
    assert sample.plan_dist_m == 10.5 and sample.n_actions == 2 and sample.action_s == 5
    assert sample.zones_on_path == 2 and sample.exp_wait_s == 8 and sample.floors == 1
    assert sample.drain_rate_5m == pytest.approx(6.0)


def test_battery_feature_excludes_charging_history_and_failed_jobs(tmp_path):
    context = {"plan_dist_m": 10, "n_actions": 1, "action_s": 2, "zones_on_path": 0,
               "exp_wait_s": 0, "floors": 0}
    run = _write_run(
        tmp_path,
        events=(
            {"ts": 170, "kind": "job.assigned", "job_id": "J1", "robot_id": "R1", "data": context},
            {"ts": 180, "kind": "job.failed", "job_id": "J1", "robot_id": "R1"},
        ),
        states=(
            _state(160, 1, robot="R1", battery=50, charging=True),
            _state(170, 2, robot="R1", battery=60, charging=False),
        ),
    )

    result = extract_battery_features(preprocess_run(run))

    assert result.samples == ()
    assert result.rejected[0].reason == "job.failed"


def test_battery_feature_separates_missing_snapshot_values(tmp_path):
    run = _write_run(
        tmp_path,
        events=(
            {"ts": 170, "kind": "job.assigned", "job_id": "J1", "robot_id": "R1", "data": {}},
            {"ts": 180, "kind": "job.success", "job_id": "J1", "robot_id": "R1"},
        ),
        states=(
            _state(160, 1, robot="R1", battery=50, charging=False),
            _state(170, 2, robot="R1", battery=49, charging=False),
            _state(180, 3, robot="R1", battery=48, charging=False),
        ),
    )

    result = extract_battery_features(preprocess_run(run))

    assert result.samples == ()
    assert result.rejected[0].reason.startswith("missing_feature:")
    assert "plan_dist_m" in result.rejected[0].reason


def test_seed_split_keeps_a_run_together_and_excludes_evaluation_seed(tmp_path):
    runs = []
    for index, seed in enumerate((101, 101, 102, 901), start=1):
        run = _write_run(tmp_path / str(index), meta={"run_id": f"run-{index}", "seed": seed})
        runs.append(preprocess_run(run))

    plan = plan_seed_splits(runs)

    assert [(item.run_id, item.seed, item.split) for item in plan.runs] == [
        ("run-1", 101, "train"),
        ("run-2", 101, "train"),
        ("run-3", 102, "val"),
    ]
    assert plan.excluded == ({"run_id": "run-4", "reason": "evaluation_seed"},)


def test_register_and_check_dataset_hashes(tmp_path):
    run = _write_run(tmp_path / "source", meta={"run_id": "run-1", "seed": 101})
    plan = plan_seed_splits([preprocess_run(run)])
    dataset = tmp_path / "datasets" / "v1"
    dataset.mkdir(parents=True)
    (dataset / "battery.parquet").write_bytes(b"sample-data")

    manifest = register_dataset(
        dataset,
        version="v1",
        plan=plan,
        files=["battery.parquet"],
        feature_version="1",
        commit="abc1234",
    )

    assert len(manifest["sha256"]) == 64
    assert check_dataset(dataset)["sha256"] == manifest["sha256"]

    (dataset / "battery.parquet").write_bytes(b"tampered")
    with pytest.raises(DatasetError, match="파일 해시가 다릅니다"):
        check_dataset(dataset)


def test_training_manifest_rejects_evaluation_seed(tmp_path):
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    (dataset / "data.parquet").write_bytes(b"data")
    plan = SplitPlan(runs=(RunSplit("eval", 901, "train"),), excluded=())
    register_dataset(
        dataset, version="v1", plan=plan, files=["data.parquet"], feature_version="1", commit="abc",
    )
    with pytest.raises(DatasetError, match="평가 seed"):
        check_dataset(dataset)


@pytest.mark.parametrize("occupied", [False, True, 0, 1])
def test_extracts_congestion_zone_snapshot_and_wait_label(tmp_path, occupied):
    zone = {
        "map_id": "floor-1", "zone_id": "z1", "gate_id": "west", "dir": "east",
        "entries_1m": 2, "entries_3m": 5, "queue_len": 1, "queue_len_dir": 1,
        "reserved_ahead": 2, "avg_pass_s": 6.0, "occupied": occupied, "occ_elapsed_s": 3.0,
        "eta_to_wait_s": 4.0, "order_density": 0.5, "moving_robots": 3, "floor_cap": 5,
    }
    run = _write_run(
        tmp_path,
        events=(
            {"ts": 170, "kind": "job.assigned", "job_id": "J1", "robot_id": "R1",
             "data": {"snapshot": {"zones": [zone]}}},
            {"ts": 180, "kind": "traffic.wait_end", "job_id": "J1", "robot_id": "R1",
             "data": {"zone_id": "z1", "seconds": 7.5}},
            {"ts": 190, "kind": "job.success", "job_id": "J1", "robot_id": "R1"},
        ),
    )

    result = extract_congestion_features(preprocess_run(run))

    assert result.rejected == ()
    sample = result.samples[0]
    assert sample.wait_s == 7.5
    assert sample.baseline_wait_s == 18.0
    assert sample.entries_1m == 2 and sample.zone_id == "z1" and sample.direction == "east"
    assert sample.occupied == int(occupied)


def test_extracts_anomaly_windows_and_fault_labels(tmp_path):
    states = []
    for second in range(160, 181):
        states.append(_state(
            second, second - 159, robot="R1", x=(second - 160) * 0.1, y=0,
            v=0.1, speed_limit=1.0, released_ahead=1, sub_state="MOVING", state="EXECUTING",
            battery=90 - (second - 160) * 0.01, loc_score=0.9,
        ))
    run = _write_run(tmp_path, states=states)

    samples = extract_anomaly_features(
        preprocess_run(run),
        faults=[{"robot": "R1", "t_start": 172, "t_end": 174, "type": "slow"}],
        window_s=10, step_s=5,
    )

    assert [sample.t_end for sample in samples] == [170, 175, 180]
    assert [sample.is_fault for sample in samples] == [0, 1, 1]
    assert all(sample.v_mean == pytest.approx(0.1) for sample in samples)
    assert all(sample.gap_s == 1 for sample in samples)
    assert all(sample.released_ahead == 1 for sample in samples)


def test_congestion_label_sums_waits_of_the_same_job_and_zone(tmp_path):
    """대기열에서 자리를 옮길 때마다 wait_end 가 따로 남는다: 라벨은 그 작업이 그 존에서 기다린 시간 합이다."""
    zone = {
        "map_id": "floor-1", "zone_id": "z1", "gate_id": "west", "dir": "east",
        "entries_1m": 0, "entries_3m": 0, "queue_len": 2, "queue_len_dir": 2,
        "reserved_ahead": 1, "avg_pass_s": 6.0, "occupied": True, "occ_elapsed_s": 3.0,
        "eta_to_wait_s": 4.0, "order_density": 0.5, "moving_robots": 3, "floor_cap": 5,
    }
    run = _write_run(
        tmp_path,
        events=(
            {"ts": 170, "kind": "job.assigned", "job_id": "J1", "robot_id": "R1",
             "data": {"snapshot": {"zones": [zone]}}},
            {"ts": 180, "kind": "traffic.wait_end", "job_id": "J1", "robot_id": "R1",
             "data": {"zone_id": "z1", "seconds": 7.5}},
            {"ts": 185, "kind": "traffic.wait_end", "job_id": "J1", "robot_id": "R1",
             "data": {"zone_id": "z1", "seconds": 4.0}},
            {"ts": 186, "kind": "traffic.wait_end", "job_id": "J1", "robot_id": "R1",
             "data": {"zone_id": "z2", "seconds": 9.0}},
            {"ts": 190, "kind": "job.success", "job_id": "J1", "robot_id": "R1"},
        ),
    )

    sample = extract_congestion_features(preprocess_run(run)).samples[0]
    assert sample.wait_s == 11.5
