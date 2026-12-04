"""AI 학습 실행 이력과 진행률을 공유 ``fms.db``에 저장한다."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import time
from typing import Any, Mapping, Optional


STATUSES = {"running", "preempted", "succeeded", "failed"}
TERMINAL = {"succeeded", "failed"}
TRANSITIONS = {
    "running": {"running", "preempted", "succeeded", "failed"},
    "preempted": {"preempted", "running", "failed"},
    "succeeded": set(),
    "failed": set(),
}
MODULES = {
    "congestion": "AI1_CONGESTION",
    "battery": "AI2_BATTERY",
    "anomaly": "AI3_ANOMALY",
}
KINDS = {module: kind for kind, module in MODULES.items()}
DB_STATUSES = {
    "running": "RUNNING",
    "preempted": "STALE",
    "succeeded": "SUCCEEDED",
    "failed": "FAILED",
}
API_STATUSES = {value: key for key, value in DB_STATUSES.items()}


class TrainingRunError(ValueError):
    pass


class TrainingRunNotFound(TrainingRunError):
    pass


def _json(value, default):
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


def _stamp(value: float) -> float:
    """fms.db 시각 컬럼은 UTC epoch 초 (INF-01). API 로 낼 때는 _iso."""
    return float(value)


def _iso(value) -> Optional[str]:
    if value is None or isinstance(value, str):   # v1 시절 ISO 문자열은 그대로
        return value
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat(timespec="microseconds")


def _run_number(run_id: str) -> int:
    raw = str(run_id)
    if raw.startswith("train-"):
        raw = raw[6:]
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise TrainingRunNotFound(f"학습 실행을 찾을 수 없습니다: {run_id}") from exc


def _row(row) -> dict[str, Any]:
    hyperparams = _json(row[5], {})
    progress = _json(row[6], {})
    metrics = _json(row[7], {})
    return {
        "id": f"train-{row[0]}",
        "kind": KINDS[row[1]],
        "model_name": row[2],
        "dataset_sha256": row[3],
        "status": API_STATUSES[row[4]],
        "epoch": int(progress.get("epoch", 0)),
        "total_epochs": int(hyperparams.get("total_epochs", 0)),
        "progress": float(progress.get("ratio", 0.0)),
        "params": dict(hyperparams.get("params", {})),
        "metrics": dict(metrics),
        "message": progress.get("message") or row[8],
        "created_at": _iso(row[9]),
        "updated_at": _iso(row[10]),
        "finished_at": _iso(row[11]),
    }


class TrainingRunStore:
    """``Data.sql``의 AI 테이블을 사용하는 학습 실행 저장소."""

    _SELECT = """SELECT r.train_id, r.module, r.script, d.sha256, r.status,
                         r.hyperparams, r.progress, r.test_metrics, r.error,
                         r.started_at, r.last_report_at, r.finished_at
                    FROM ai_training_run r
                    JOIN ai_dataset d ON d.dataset_id = r.dataset_id"""

    def __init__(self, app_db, *, events=None, clock=time.time) -> None:
        self.db = app_db
        self.events = events
        self._clock = clock

    def _event(self, event_kind: str, **data) -> None:
        if self.events is not None:
            self.events.record(event_kind, **data)

    def create(
        self,
        *,
        kind: str,
        model_name: str,
        dataset_sha256: str,
        total_epochs: int,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in MODULES:
            raise TrainingRunError("kind는 congestion, battery, anomaly 중 하나여야 합니다")
        if not model_name.strip():
            raise TrainingRunError("model_name이 필요합니다")
        if len(dataset_sha256) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in dataset_sha256):
            raise TrainingRunError("dataset_sha256은 64자리 16진수여야 합니다")
        if total_epochs <= 0:
            raise TrainingRunError("total_epochs는 0보다 커야 합니다")

        module = MODULES[kind]
        sha256 = dataset_sha256.lower()
        dataset_id = f"{kind}-{sha256}"
        now = _stamp(self._clock())
        values = dict(params or {})
        try:
            seed = int(values.get("seed", 0) or 0)
        except (TypeError, ValueError):
            seed = 0
        hyperparams = json.dumps(
            {"params": values, "total_epochs": total_epochs}, ensure_ascii=False,
        )
        progress = json.dumps(
            {"epoch": 0, "total_epochs": total_epochs, "ratio": 0.0, "message": None},
            ensure_ascii=False,
        )

        with self.db.transaction() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO ai_dataset(
                       dataset_id, module, source, split_seed, splits, samples, features,
                       gcs_uri, sha256
                   ) VALUES (?,?,?,?,?,?,?,?,?)""",
                (dataset_id, module, "training-api", seed, "{}", "{}", "{}",
                 f"sha256://{sha256}", sha256),
            )
            cursor = conn.execute(
                """INSERT INTO ai_training_run(
                       module, dataset_id, script, status, hyperparams, progress,
                       test_metrics, random_seed, last_report_at, started_at
                   ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (module, dataset_id, model_name.strip(), "RUNNING", hyperparams, progress,
                 "{}", seed, now, now),
            )
            run_id = f"train-{cursor.lastrowid}"

        self._event("training.started", kind=kind, training_id=run_id,
                    model_name=model_name, total_epochs=total_epochs)
        return self.get(run_id)

    def get(self, run_id: str) -> dict[str, Any]:
        rows = self.db.query(self._SELECT + " WHERE r.train_id = ?", (_run_number(run_id),))
        if not rows:
            raise TrainingRunNotFound(f"학습 실행을 찾을 수 없습니다: {run_id}")
        return _row(rows[0])

    def list(self, *, kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = self._SELECT
        args: list[Any] = []
        if kind is not None:
            if kind not in MODULES:
                raise TrainingRunError("kind는 congestion, battery, anomaly 중 하나여야 합니다")
            sql += " WHERE r.module = ?"
            args.append(MODULES[kind])
        sql += " ORDER BY r.last_report_at DESC, r.train_id DESC LIMIT ?"
        args.append(limit)
        return [_row(row) for row in self.db.query(sql, args)]

    def cleanup_stale(self, *, stale_after_s: float = 3600.0) -> list[dict[str, Any]]:
        """오랫동안 진행 보고가 없는 running 실행만 실패로 마감한다."""
        if stale_after_s <= 0:
            raise TrainingRunError("stale_after_s는 0보다 커야 합니다")
        cutoff = _stamp(self._clock() - float(stale_after_s))
        rows = self.db.query(
            """SELECT train_id FROM ai_training_run
                 WHERE status='RUNNING' AND last_report_at < ?
                 ORDER BY last_report_at""",
            (cutoff,),
        )
        cleaned = []
        for row in rows:
            run_id = f"train-{row[0]}"
            current = self.get(run_id)
            cleaned.append(self.update(
                run_id, epoch=current["epoch"], status="failed",
                metrics=current["metrics"], message="진행 보고 시간 초과로 정리됨",
            ))
        return cleaned

    def update(
        self,
        run_id: str,
        *,
        epoch: int,
        status: str = "running",
        metrics: Mapping[str, Any] | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        current = self.get(run_id)
        if status not in STATUSES:
            raise TrainingRunError(f"알 수 없는 학습 상태입니다: {status}")
        if status not in TRANSITIONS[current["status"]]:
            raise TrainingRunError(f"학습 상태를 {current['status']}에서 {status}(으)로 바꿀 수 없습니다")
        if epoch < current["epoch"] or epoch > current["total_epochs"]:
            raise TrainingRunError("epoch는 이전 값 이상, total_epochs 이하여야 합니다")
        if status == "succeeded" and epoch != current["total_epochs"]:
            raise TrainingRunError("성공 완료 시 epoch는 total_epochs와 같아야 합니다")

        now = _stamp(self._clock())
        ratio = epoch / current["total_epochs"]
        finished_at = now if status in TERMINAL else None
        metric_values = dict(metrics or {})
        progress = json.dumps(
            {"epoch": epoch, "total_epochs": current["total_epochs"],
             "ratio": ratio, "message": message}, ensure_ascii=False,
        )
        best_val_loss = metric_values.get("val_loss")
        if not isinstance(best_val_loss, (int, float)):
            best_val_loss = None
        with self.db.transaction() as conn:
            conn.execute(
                """UPDATE ai_training_run
                      SET status=?, progress=?, test_metrics=?, best_val_loss=?, error=?,
                          last_report_at=?, finished_at=?
                    WHERE train_id=?""",
                (DB_STATUSES[status], progress,
                 json.dumps(metric_values, ensure_ascii=False), best_val_loss,
                 message if status == "failed" else None, now, finished_at,
                 _run_number(run_id)),
            )

        event_kind = "training.completed" if status == "succeeded" else (
            "training.failed" if status == "failed" else (
                "training.preempted" if status == "preempted" else "training.progress"))
        self._event(event_kind, kind=current["kind"], training_id=run_id,
                    epoch=epoch, total_epochs=current["total_epochs"], progress=ratio,
                    message=message)
        return self.get(run_id)
