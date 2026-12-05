"""AIS-18 학습 실행 기록·진행 보고."""
from __future__ import annotations

import pytest

from fms_server.appdb import AppDb
from fms_server.events import EventLog
from fms_server.training import TrainingRunError, TrainingRunStore


@pytest.fixture
def store(tmp_path):
    events = EventLog(tmp_path)
    db = AppDb(tmp_path)
    try:
        yield TrainingRunStore(db, events=events), events
    finally:
        db.close()
        events.stop()


def test_records_progress_preemption_resume_and_completion(store):
    training, events = store
    run = training.create(
        kind="congestion", model_name="synth3-v1", dataset_sha256="a" * 64,
        total_epochs=10, params={"learning_rate": 0.05},
    )
    assert run["status"] == "running" and run["progress"] == 0

    run = training.update(run["id"], epoch=3, metrics={"loss": 1.2})
    assert run["progress"] == pytest.approx(0.3)
    run = training.update(run["id"], epoch=3, status="preempted", message="spot preempted")
    assert run["status"] == "preempted"
    run = training.update(run["id"], epoch=3, status="running")
    assert run["status"] == "running"
    run = training.update(run["id"], epoch=10, status="succeeded", metrics={"mae": 4.2})
    assert run["status"] == "succeeded" and run["finished_at"] is not None

    events.flush()
    kinds = [row["kind"] for row in events.query(ascending=True)]
    assert kinds == ["training.started", "training.progress", "training.preempted",
                     "training.progress", "training.completed"]


def test_rejects_epoch_regression_and_terminal_update(store):
    training, _ = store
    run = training.create(
        kind="battery", model_name="battery-v1", dataset_sha256="b" * 64, total_epochs=2,
    )
    training.update(run["id"], epoch=1)
    with pytest.raises(TrainingRunError, match="이전 값 이상"):
        training.update(run["id"], epoch=0)
    training.update(run["id"], epoch=2, status="succeeded")
    with pytest.raises(TrainingRunError, match="바꿀 수 없습니다"):
        training.update(run["id"], epoch=2)


def test_list_filters_kind(store):
    training, _ = store
    training.create(kind="battery", model_name="b", dataset_sha256="c" * 64, total_epochs=1)
    training.create(kind="anomaly", model_name="a", dataset_sha256="d" * 64, total_epochs=1)
    assert [run["kind"] for run in training.list(kind="battery")] == ["battery"]


def test_cleanup_marks_only_stale_running_runs_failed(tmp_path):
    events = EventLog(tmp_path)
    db = AppDb(tmp_path)
    now = [1_000.0]
    try:
        training = TrainingRunStore(db, events=events, clock=lambda: now[0])
        stale = training.create(
            kind="battery", model_name="stale", dataset_sha256="a" * 64, total_epochs=10)
        preempted = training.create(
            kind="anomaly", model_name="resume", dataset_sha256="b" * 64, total_epochs=10)
        training.update(preempted["id"], epoch=2, status="preempted")
        now[0] += 3_601

        cleaned = training.cleanup_stale(stale_after_s=3_600)

        assert [run["id"] for run in cleaned] == [stale["id"]]
        assert cleaned[0]["status"] == "failed"
        assert training.get(preempted["id"])["status"] == "preempted"
    finally:
        db.close()
        events.stop()


def test_training_times_epoch_in_db_iso_in_api(tmp_path):
    """INF-01: ai_training_run 시각은 epoch 초(REAL), API 응답은 ISO 8601 UTC."""
    from fms_server.appdb import AppDb
    from fms_server.training import TrainingRunStore

    db = AppDb(tmp_path)
    try:
        store = TrainingRunStore(db, clock=lambda: 1_700_000_000.25)
        run = store.create(kind="congestion", model_name="m", dataset_sha256="b" * 64, total_epochs=2)
        row = db.query("SELECT started_at, last_report_at FROM ai_training_run")[0]
        assert row["started_at"] == 1_700_000_000.25 and isinstance(row["last_report_at"], float)
        assert run["created_at"].startswith("2023-11-14T22:13:20.25") and run["created_at"].endswith("+00:00")
    finally:
        db.close()
