"""운행 기록 정제의 공통 단계.

특징 생성과 데이터셋 분할은 별도 단계에서 처리한다. 이 모듈은 원본 행을
조용히 버리지 않고, 제외 이유와 함께 ``rejected`` 에 분리해 데이터 손실을
추적할 수 있게 한다.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping


DEFAULT_WARMUP_SECONDS = 60
MAX_VALID_CPU_PERCENT = 90.0


class DatasetError(ValueError):
    """운행 폴더의 필수 계약을 읽을 수 없을 때 발생한다."""


@dataclass(frozen=True)
class MapBounds:
    """맵 좌표의 유효 범위. 경계 위 좌표는 유효하다."""

    min_x: float
    min_y: float
    max_x: float
    max_y: float

    def __post_init__(self) -> None:
        values = (self.min_x, self.min_y, self.max_x, self.max_y)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("맵 범위는 유한한 수여야 합니다")
        if self.min_x > self.max_x or self.min_y > self.max_y:
            raise ValueError("맵 범위의 최솟값은 최댓값보다 클 수 없습니다")

    def contains(self, x: float, y: float) -> bool:
        return self.min_x <= x <= self.max_x and self.min_y <= y <= self.max_y


@dataclass(frozen=True)
class RejectedRecord:
    """정제 과정에서 제외된 원본 행과 그 이유."""

    source: str
    line_number: int | None
    reason: str
    record: Mapping[str, Any] | None


@dataclass(frozen=True)
class PreprocessedRun:
    """정제된 한 운행과 제외 행."""

    run_id: str
    meta: Mapping[str, Any]
    valid: bool
    invalid_reason: str | None
    events: tuple[Mapping[str, Any], ...]
    states: tuple[Mapping[str, Any], ...]
    rejected: tuple[RejectedRecord, ...]

    @property
    def missing(self) -> tuple[RejectedRecord, ...]:
        """필수 필드가 빠져 별도로 분리된 행."""

        return tuple(row for row in self.rejected if row.reason.startswith("missing:"))


@dataclass(frozen=True)
class BatterySample:
    """작업 배정 시점의 AI-2 특징과 성공 시점 라벨."""

    run_id: str
    job_id: str
    robot_id: str
    t_assign: float
    soc_now: float
    plan_dist_m: float
    drain_rate_5m: float
    n_actions: int
    action_s: float
    zones_on_path: int
    exp_wait_s: float
    floors: int
    soc_end: float


@dataclass(frozen=True)
class FeatureRejection:
    """특징 행을 만들지 못한 작업과 이유."""

    job_id: str | None
    reason: str


@dataclass(frozen=True)
class BatteryFeatureResult:
    samples: tuple[BatterySample, ...]
    rejected: tuple[FeatureRejection, ...]


@dataclass(frozen=True)
class CongestionSample:
    run_id: str
    job_id: str
    robot_id: str
    map_id: str
    zone_id: str
    gate_id: str
    direction: str
    t_assign: float
    entries_1m: int
    entries_3m: int
    queue_len: int
    queue_len_dir: int
    reserved_ahead: int
    avg_pass_s: float
    occupied: int
    occ_elapsed_s: float
    eta_to_wait_s: float
    order_density: float
    moving_robots: int
    floor_cap: int
    wait_s: float
    baseline_wait_s: float


@dataclass(frozen=True)
class CongestionFeatureResult:
    samples: tuple[CongestionSample, ...]
    rejected: tuple[FeatureRejection, ...]


@dataclass(frozen=True)
class AnomalySample:
    run_id: str
    robot_id: str
    t_end: float
    v_mean: float
    v_cmd_ratio: float
    disp_m: float
    released_ahead: int
    waiting: int
    stop_s: float
    soc_slope: float
    pose_jump: float
    loc_score: float
    gap_s: float
    is_fault: int
    fault_type: str | None
    stall_rule: int


@dataclass(frozen=True)
class RunSplit:
    run_id: str
    seed: int
    split: str


@dataclass(frozen=True)
class SplitPlan:
    runs: tuple[RunSplit, ...]
    excluded: tuple[Mapping[str, str], ...]


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _read_jsonl(path: Path) -> tuple[list[tuple[int, Mapping[str, Any]]], list[RejectedRecord]]:
    source = path.name
    rows: list[tuple[int, Mapping[str, Any]]] = []
    rejected: list[RejectedRecord] = []
    if not path.exists():
        rejected.append(RejectedRecord(source, None, "missing_file", None))
        return rows, rejected

    with path.open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                rejected.append(RejectedRecord(source, line_number, "invalid_json", None))
                continue
            if not isinstance(value, dict):
                rejected.append(RejectedRecord(source, line_number, "not_object", None))
                continue
            rows.append((line_number, value))
    return rows, rejected


def _meta_bounds(meta: Mapping[str, Any]) -> MapBounds | None:
    raw = meta.get("map_bounds")
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        keys = ("min_x", "min_y", "max_x", "max_y")
        values = [_finite_number(raw.get(key)) for key in keys]
    elif isinstance(raw, (list, tuple)) and len(raw) == 4:
        values = [_finite_number(value) for value in raw]
    else:
        raise DatasetError("meta.json의 map_bounds 형식이 올바르지 않습니다")
    if any(value is None for value in values):
        raise DatasetError("meta.json의 map_bounds에는 유한한 수 4개가 필요합니다")
    return MapBounds(*values)  # type: ignore[arg-type]


def _missing_fields(record: Mapping[str, Any], fields: Iterable[str]) -> list[str]:
    return [field for field in fields if field not in record or record[field] is None]


def _invalid_run_reason(meta: Mapping[str, Any]) -> str | None:
    if meta.get("valid") is False:
        return str(meta.get("invalid_reason") or "valid=false")
    cpu_max = _finite_number(meta.get("cpu_max"))
    if cpu_max is not None and cpu_max > MAX_VALID_CPU_PERCENT:
        return "cpu>90"
    return None


def preprocess_run(
    run_dir: str | Path,
    *,
    bounds: MapBounds | None = None,
) -> PreprocessedRun:
    """한 운행 폴더의 이벤트와 State를 정제한다.

    이벤트는 ``ts``, State는 ``recv_ts`` 순으로 정렬한다. 워밍업, 맵 밖
    좌표, 로봇별 ``header_id`` 역행 행과 결측 행은 반환값의 ``rejected``에
    이유별로 분리된다. ``meta.valid=false`` 또는 CPU 최대 사용률 90% 초과
    운행은 전체를 제외한다.
    """

    directory = Path(run_dir)
    meta_path = directory / "meta.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise DatasetError(f"meta.json이 없습니다: {directory}") from exc
    except json.JSONDecodeError as exc:
        raise DatasetError(f"meta.json이 올바른 JSON이 아닙니다: {directory}") from exc
    if not isinstance(meta, dict):
        raise DatasetError("meta.json의 최상위 값은 객체여야 합니다")

    run_id = str(meta.get("run_id") or directory.name)
    invalid_reason = _invalid_run_reason(meta)
    if invalid_reason is not None:
        rejected = (RejectedRecord("meta.json", None, f"invalid_run:{invalid_reason}", meta),)
        return PreprocessedRun(run_id, meta, False, invalid_reason, (), (), rejected)

    missing_meta = _missing_fields(meta, ("started_at",))
    started_at = _finite_number(meta.get("started_at"))
    if missing_meta or started_at is None:
        reason = "missing_meta:started_at" if missing_meta else "invalid_meta:started_at"
        rejected = (RejectedRecord("meta.json", None, reason, meta),)
        return PreprocessedRun(run_id, meta, False, reason, (), (), rejected)

    warmup_raw = meta.get("warmup_s", DEFAULT_WARMUP_SECONDS)
    warmup_s = _finite_number(warmup_raw)
    if warmup_s is None or warmup_s < 0:
        reason = "invalid_meta:warmup_s"
        rejected = (RejectedRecord("meta.json", None, reason, meta),)
        return PreprocessedRun(run_id, meta, False, reason, (), (), rejected)
    cutoff = started_at + warmup_s
    active_bounds = bounds if bounds is not None else _meta_bounds(meta)

    event_rows, rejected = _read_jsonl(directory / "events.jsonl")
    state_rows, state_rejected = _read_jsonl(directory / "state.jsonl")
    rejected.extend(state_rejected)

    events: list[Mapping[str, Any]] = []
    sortable_events: list[tuple[float, int, Mapping[str, Any]]] = []
    for line_number, record in event_rows:
        if "ts" not in record or record["ts"] is None:
            rejected.append(RejectedRecord("events.jsonl", line_number, "missing:ts", record))
            continue
        ts = _finite_number(record["ts"])
        if ts is None:
            rejected.append(RejectedRecord("events.jsonl", line_number, "invalid:ts", record))
            continue
        if ts < cutoff:
            rejected.append(RejectedRecord("events.jsonl", line_number, "warmup", record))
            continue
        sortable_events.append((ts, line_number, record))
    sortable_events.sort(key=lambda row: (row[0], row[1]))
    events.extend(record for _, _, record in sortable_events)

    candidates: list[tuple[float, int, str, int, Mapping[str, Any]]] = []
    required_state = ("recv_ts", "robot_id", "header_id", "x", "y")
    for line_number, record in state_rows:
        missing = _missing_fields(record, required_state)
        if missing:
            rejected.append(RejectedRecord(
                "state.jsonl", line_number, f"missing:{','.join(sorted(missing))}", record,
            ))
            continue
        recv_ts = _finite_number(record["recv_ts"])
        header_id = _finite_number(record["header_id"])
        x = _finite_number(record["x"])
        y = _finite_number(record["y"])
        if None in (recv_ts, header_id, x, y) or int(header_id) != header_id:
            rejected.append(RejectedRecord("state.jsonl", line_number, "invalid:numeric", record))
            continue
        if recv_ts < cutoff:
            rejected.append(RejectedRecord("state.jsonl", line_number, "warmup", record))
            continue
        if active_bounds is not None and not active_bounds.contains(x, y):
            rejected.append(RejectedRecord("state.jsonl", line_number, "out_of_bounds", record))
            continue
        candidates.append((recv_ts, line_number, str(record["robot_id"]), int(header_id), record))

    candidates.sort(key=lambda row: (row[0], row[1]))
    states: list[Mapping[str, Any]] = []
    last_header: dict[str, int] = {}
    for _, line_number, robot_id, header_id, record in candidates:
        previous = last_header.get(robot_id)
        if previous is not None and header_id < previous:
            rejected.append(RejectedRecord("state.jsonl", line_number, "header_id_regression", record))
            continue
        last_header[robot_id] = header_id
        states.append(record)

    return PreprocessedRun(
        run_id=run_id,
        meta=meta,
        valid=True,
        invalid_reason=None,
        events=tuple(events),
        states=tuple(states),
        rejected=tuple(rejected),
    )


def _event_data(event: Mapping[str, Any]) -> dict[str, Any]:
    data = event.get("data")
    merged = dict(data) if isinstance(data, Mapping) else {}
    snapshot = merged.get("snapshot")
    if isinstance(snapshot, Mapping):
        merged.update(snapshot)
    return merged


def _last_state_at(
    states: list[Mapping[str, Any]],
    timestamp: float,
) -> Mapping[str, Any] | None:
    found = None
    for state in states:
        recv_ts = _finite_number(state.get("recv_ts"))
        if recv_ts is None:
            continue
        if recv_ts > timestamp:
            break
        found = state
    return found


def _battery_value(state: Mapping[str, Any] | None) -> float | None:
    if state is None:
        return None
    value = state.get("battery")
    if isinstance(value, Mapping):
        value = value.get("charge")
    return _finite_number(value)


def _drain_rate_5m(states: list[Mapping[str, Any]], timestamp: float) -> float | None:
    usable: list[tuple[float, float]] = []
    for state in states:
        recv_ts = _finite_number(state.get("recv_ts"))
        if recv_ts is None or recv_ts < timestamp - 300 or recv_ts > timestamp:
            continue
        if state.get("charging") is True:
            continue
        battery = _battery_value(state)
        if battery is not None:
            usable.append((recv_ts, battery))
    if len(usable) < 2 or usable[-1][0] <= usable[0][0]:
        return None
    minutes = (usable[-1][0] - usable[0][0]) / 60.0
    return max(0.0, (usable[0][1] - usable[-1][1]) / minutes)


def _number_from(data: Mapping[str, Any], key: str) -> float | None:
    return _finite_number(data.get(key))


def _battery_context(data: Mapping[str, Any]) -> dict[str, float | int | None]:
    plan_dist = _number_from(data, "plan_dist_m")
    if plan_dist is None and isinstance(data.get("path_distances"), list):
        distances = [_finite_number(value) for value in data["path_distances"]]
        if distances and all(value is not None for value in distances):
            plan_dist = sum(value for value in distances if value is not None)

    commands = data.get("commands")
    action_commands = []
    if isinstance(commands, list):
        action_commands = [command for command in commands if isinstance(command, Mapping)]
    n_actions_value = _number_from(data, "n_actions")
    if n_actions_value is None and action_commands:
        n_actions_value = float(len(action_commands))
    action_s = _number_from(data, "action_s")
    if action_s is None and action_commands:
        durations = [_finite_number(command.get("duration_s", command.get("duration", 0))) for command in action_commands]
        if all(duration is not None for duration in durations):
            action_s = sum(duration for duration in durations if duration is not None)

    zones = data.get("zones_on_path")
    if isinstance(zones, list):
        zones_on_path = len(zones)
    else:
        zones_number = _finite_number(zones)
        if zones_number is None and isinstance(data.get("zones"), list):
            zones_number = float(len(data["zones"]))
        zones_on_path = int(zones_number) if zones_number is not None and int(zones_number) == zones_number else None

    floors_number = _number_from(data, "floors")
    floors = int(floors_number) if floors_number is not None and int(floors_number) == floors_number else None
    n_actions = int(n_actions_value) if n_actions_value is not None and int(n_actions_value) == n_actions_value else None
    return {
        "plan_dist_m": plan_dist,
        "n_actions": n_actions,
        "action_s": action_s,
        "zones_on_path": zones_on_path,
        "exp_wait_s": _number_from(data, "exp_wait_s"),
        "floors": floors,
    }


def extract_battery_features(run: PreprocessedRun) -> BatteryFeatureResult:
    """정제된 운행에서 작업 단위 AI-2 특징과 라벨을 만든다.

    모든 값은 배정 시점 이전 State와 ``job.assigned`` 스냅샷만 사용한다.
    실패·취소·미완료 작업과 필수 특징 결측은 이유와 함께 분리한다.
    """

    if not run.valid:
        return BatteryFeatureResult((), (FeatureRejection(None, f"invalid_run:{run.invalid_reason}"),))

    states_by_robot: dict[str, list[Mapping[str, Any]]] = {}
    for state in run.states:
        states_by_robot.setdefault(str(state.get("robot_id")), []).append(state)

    terminals: dict[str, list[Mapping[str, Any]]] = {}
    for event in run.events:
        kind = str(event.get("kind", ""))
        if kind not in {"job.success", "job.failed", "job.canceled"}:
            continue
        job_id = event.get("job_id")
        if job_id is not None:
            terminals.setdefault(str(job_id), []).append(event)

    samples: list[BatterySample] = []
    rejected: list[FeatureRejection] = []
    for event in run.events:
        if event.get("kind") != "job.assigned":
            continue
        job_id_raw, robot_id_raw = event.get("job_id"), event.get("robot_id")
        job_id = str(job_id_raw) if job_id_raw is not None else None
        if job_id is None or robot_id_raw is None:
            rejected.append(FeatureRejection(job_id, "missing_identity"))
            continue
        robot_id = str(robot_id_raw)
        t_assign = _finite_number(event.get("ts"))
        if t_assign is None:
            rejected.append(FeatureRejection(job_id, "missing_t_assign"))
            continue

        terminal = next((candidate for candidate in terminals.get(job_id, [])
                         if (_finite_number(candidate.get("ts")) or -math.inf) >= t_assign), None)
        if terminal is None:
            rejected.append(FeatureRejection(job_id, "unfinished"))
            continue
        if terminal.get("kind") != "job.success":
            rejected.append(FeatureRejection(job_id, str(terminal.get("kind"))))
            continue
        t_success = _finite_number(terminal.get("ts"))
        if t_success is None:
            rejected.append(FeatureRejection(job_id, "missing_t_success"))
            continue

        robot_states = states_by_robot.get(robot_id, [])
        soc_now = _battery_value(_last_state_at(robot_states, t_assign))
        soc_end = _battery_value(_last_state_at(robot_states, t_success))
        drain_rate = _drain_rate_5m(robot_states, t_assign)
        context = _battery_context(_event_data(event))
        values = {"soc_now": soc_now, "soc_end": soc_end, "drain_rate_5m": drain_rate, **context}
        missing = sorted(key for key, value in values.items() if value is None)
        if missing:
            rejected.append(FeatureRejection(job_id, f"missing_feature:{','.join(missing)}"))
            continue

        samples.append(BatterySample(
            run_id=run.run_id,
            job_id=job_id,
            robot_id=robot_id,
            t_assign=t_assign,
            soc_now=float(soc_now),
            plan_dist_m=float(context["plan_dist_m"]),
            drain_rate_5m=float(drain_rate),
            n_actions=int(context["n_actions"]),
            action_s=float(context["action_s"]),
            zones_on_path=int(context["zones_on_path"]),
            exp_wait_s=float(context["exp_wait_s"]),
            floors=int(context["floors"]),
            soc_end=float(soc_end),
        ))

    return BatteryFeatureResult(tuple(samples), tuple(rejected))


def extract_congestion_features(run: PreprocessedRun) -> CongestionFeatureResult:
    """배정 이벤트의 점유 존 스냅샷으로 AI-1 특징을 만든다."""

    if not run.valid:
        return CongestionFeatureResult((), (FeatureRejection(None, f"invalid_run:{run.invalid_reason}"),))
    failed_jobs = {
        str(event.get("job_id")) for event in run.events
        if event.get("kind") in {"job.failed", "job.canceled"} and event.get("job_id") is not None
    }
    wait_labels: dict[tuple[str, str], float] = {}
    for event in run.events:
        if event.get("kind") != "traffic.wait_end" or event.get("job_id") is None:
            continue
        data = _event_data(event)
        zone_id = data.get("zone_id")
        seconds = _finite_number(data.get("seconds"))
        if zone_id is not None and seconds is not None:
            # 대기열에서 한 칸씩 당길 때마다 wait_end 가 따로 남는다: 같은 작업·존의 대기는 모두 더한다
            key = (str(event["job_id"]), str(zone_id))
            wait_labels[key] = wait_labels.get(key, 0.0) + seconds

    samples: list[CongestionSample] = []
    rejected: list[FeatureRejection] = []
    numeric_ints = ("entries_1m", "entries_3m", "queue_len", "queue_len_dir",
                    "reserved_ahead", "occupied", "moving_robots", "floor_cap")
    numeric_floats = ("avg_pass_s", "occ_elapsed_s", "eta_to_wait_s", "order_density")
    for event in run.events:
        if event.get("kind") != "job.assigned":
            continue
        job_id_raw, robot_id_raw = event.get("job_id"), event.get("robot_id")
        job_id = str(job_id_raw) if job_id_raw is not None else None
        if job_id is None or robot_id_raw is None:
            rejected.append(FeatureRejection(job_id, "missing_identity"))
            continue
        if job_id in failed_jobs:
            rejected.append(FeatureRejection(job_id, "failed_or_canceled"))
            continue
        t_assign = _finite_number(event.get("ts"))
        data = _event_data(event)
        zones = data.get("zones")
        if not isinstance(zones, list) or not zones:
            rejected.append(FeatureRejection(job_id, "missing_feature:zones"))
            continue
        for zone in zones:
            if not isinstance(zone, Mapping):
                rejected.append(FeatureRejection(job_id, "invalid_feature:zone"))
                continue
            identities = ("map_id", "zone_id", "gate_id", "dir")
            missing = [key for key in identities if zone.get(key) is None]
            values = {key: _finite_number(zone.get(key)) for key in (*numeric_ints, *numeric_floats)}
            # 실제 job.assigned 스냅샷은 occupied를 JSON boolean으로 보고한다.
            # _finite_number는 다른 수치 필드에 bool이 실수로 스며드는 것을
            # 막으므로, 이 이진 특징만 명시적으로 0/1로 변환한다.
            if isinstance(zone.get("occupied"), bool):
                values["occupied"] = float(int(zone["occupied"]))
            missing.extend(key for key, value in values.items() if value is None)
            if t_assign is None:
                missing.append("t_assign")
            if missing:
                rejected.append(FeatureRejection(job_id, f"missing_feature:{','.join(sorted(set(missing)))}"))
                continue
            if any(int(values[key]) != values[key] for key in numeric_ints):
                rejected.append(FeatureRejection(job_id, "invalid_feature:integer"))
                continue
            zone_id = str(zone["zone_id"])
            wait_s = wait_labels.get((job_id, zone_id), 0.0)
            baseline = (int(values["queue_len"]) + int(values["reserved_ahead"])) * float(values["avg_pass_s"])
            samples.append(CongestionSample(
                run_id=run.run_id, job_id=job_id, robot_id=str(robot_id_raw),
                map_id=str(zone["map_id"]), zone_id=zone_id, gate_id=str(zone["gate_id"]),
                direction=str(zone["dir"]), t_assign=float(t_assign),
                entries_1m=int(values["entries_1m"]), entries_3m=int(values["entries_3m"]),
                queue_len=int(values["queue_len"]), queue_len_dir=int(values["queue_len_dir"]),
                reserved_ahead=int(values["reserved_ahead"]), avg_pass_s=float(values["avg_pass_s"]),
                occupied=int(values["occupied"]), occ_elapsed_s=float(values["occ_elapsed_s"]),
                eta_to_wait_s=float(values["eta_to_wait_s"]), order_density=float(values["order_density"]),
                moving_robots=int(values["moving_robots"]), floor_cap=int(values["floor_cap"]),
                wait_s=wait_s, baseline_wait_s=baseline,
            ))
    return CongestionFeatureResult(tuple(samples), tuple(rejected))


def _window_slope(rows: list[Mapping[str, Any]], key: str) -> float:
    first, last = rows[0], rows[-1]
    t0, t1 = float(first["recv_ts"]), float(last["recv_ts"])
    v0, v1 = _finite_number(first.get(key)), _finite_number(last.get(key))
    if v0 is None or v1 is None or t1 <= t0:
        return 0.0
    return (v1 - v0) / ((t1 - t0) / 60.0)


def extract_anomaly_features(
    run: PreprocessedRun,
    *,
    faults: Iterable[Mapping[str, Any]] = (),
    window_s: float = 10.0,
    step_s: float = 1.0,
) -> tuple[AnomalySample, ...]:
    """State를 로봇별 슬라이딩 창으로 묶어 AI-3 특징을 만든다."""

    if not run.valid or window_s <= 0 or step_s <= 0:
        return ()
    fault_rows = [fault for fault in faults if isinstance(fault, Mapping)]
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for state in run.states:
        grouped.setdefault(str(state.get("robot_id")), []).append(state)

    raw: list[tuple[AnomalySample, str, float]] = []
    for robot_id, states in grouped.items():
        if len(states) < 2:
            continue
        first_t, last_t = float(states[0]["recv_ts"]), float(states[-1]["recv_ts"])
        t_end = math.ceil((first_t + window_s) / step_s) * step_s
        while t_end <= last_t + 1e-9:
            rows = [state for state in states if t_end - window_s <= float(state["recv_ts"]) <= t_end]
            if len(rows) < 2:
                t_end += step_s
                continue
            speeds = [_finite_number(row.get("v")) for row in rows]
            limits = [_finite_number(row.get("speed_limit", row.get("v_limit"))) for row in rows]
            loc_scores = [_finite_number(row.get("loc_score")) for row in rows]
            if any(value is None for value in speeds) or not any(value and value > 0 for value in limits):
                t_end += step_s
                continue
            speed_values = [abs(float(value)) for value in speeds if value is not None]
            limit_values = [float(value) for value in limits if value is not None and value > 0]
            disp_m = 0.0
            pose_jump = 0.0
            gap_s = 0.0
            for previous, current in zip(rows, rows[1:]):
                dt = float(current["recv_ts"]) - float(previous["recv_ts"])
                distance = math.hypot(float(current["x"]) - float(previous["x"]),
                                      float(current["y"]) - float(previous["y"]))
                disp_m += distance
                gap_s = max(gap_s, dt)
                previous_speed = abs(_finite_number(previous.get("v")) or 0.0)
                pose_jump = max(pose_jump, distance - previous_speed * max(dt, 0.0))
            stop_s = 0.0
            for previous, current in reversed(list(zip(rows, rows[1:]))):
                if abs(_finite_number(current.get("v")) or 0.0) >= 0.05:
                    break
                stop_s += max(0.0, float(current["recv_ts"]) - float(previous["recv_ts"]))
            overlaps = [fault for fault in fault_rows
                        if str(fault.get("robot")) == robot_id
                        and (_finite_number(fault.get("t_start")) or math.inf) <= t_end
                        and (_finite_number(fault.get("t_end")) or last_t) >= t_end - window_s]
            released = max(int(_finite_number(row.get("released_ahead")) or 0) for row in rows)
            waiting = int(any(str(row.get("sub_state", "")).upper() == "WAITING" for row in rows))
            state_name = str(rows[-1].get("state", ""))
            raw_slope = _window_slope(rows, "battery")
            sample = AnomalySample(
                run_id=run.run_id, robot_id=robot_id, t_end=t_end,
                v_mean=sum(speed_values) / len(speed_values),
                v_cmd_ratio=(sum(speed_values) / len(speed_values)) / (sum(limit_values) / len(limit_values)),
                disp_m=disp_m, released_ahead=released, waiting=waiting, stop_s=stop_s,
                soc_slope=raw_slope, pose_jump=pose_jump,
                loc_score=min(value for value in loc_scores if value is not None) if any(value is not None for value in loc_scores) else 0.0,
                gap_s=gap_s, is_fault=int(bool(overlaps)),
                fault_type=str(overlaps[0].get("type")) if overlaps else None,
                stall_rule=int(released > 0 and disp_m < 0.3),
            )
            raw.append((sample, state_name, raw_slope))
            t_end += step_s

    peer_means: dict[tuple[float, str], list[float]] = {}
    for sample, state_name, slope in raw:
        peer_means.setdefault((sample.t_end, state_name), []).append(slope)
    result = []
    for sample, state_name, slope in raw:
        peers = peer_means[(sample.t_end, state_name)]
        mean = sum(peers) / len(peers)
        result.append(AnomalySample(**{**sample.__dict__, "soc_slope": slope - mean}))
    return tuple(sorted(result, key=lambda item: (item.t_end, item.robot_id)))


def plan_seed_splits(
    runs: Iterable[PreprocessedRun],
    *,
    validation_seed: int | None = None,
    evaluation_seeds: Iterable[int] = (901, 902, 903),
) -> SplitPlan:
    """운행을 seed 단위 train/val로 나누고 평가 seed는 제외한다."""

    run_list = list(runs)
    evaluation = set(evaluation_seeds)
    valid_seeds: set[int] = set()
    excluded: list[Mapping[str, str]] = []
    prepared: list[tuple[PreprocessedRun, int]] = []
    seen_run_ids: set[str] = set()
    for run in run_list:
        if run.run_id in seen_run_ids:
            raise DatasetError(f"run_id가 중복되었습니다: {run.run_id}")
        seen_run_ids.add(run.run_id)
        if not run.valid:
            excluded.append({"run_id": run.run_id, "reason": run.invalid_reason or "invalid_run"})
            continue
        seed_value = _finite_number(run.meta.get("seed"))
        if seed_value is None or int(seed_value) != seed_value:
            excluded.append({"run_id": run.run_id, "reason": "missing_or_invalid_seed"})
            continue
        seed = int(seed_value)
        if seed in evaluation:
            excluded.append({"run_id": run.run_id, "reason": "evaluation_seed"})
            continue
        valid_seeds.add(seed)
        prepared.append((run, seed))

    if validation_seed is not None and validation_seed not in valid_seeds:
        raise DatasetError(f"검증 seed가 유효 운행에 없습니다: {validation_seed}")
    if validation_seed is None and len(valid_seeds) >= 2:
        validation_seed = max(valid_seeds)

    assignments = [
        RunSplit(run.run_id, seed, "val" if seed == validation_seed else "train")
        for run, seed in prepared
    ]
    assignments.sort(key=lambda item: (item.seed, item.run_id))
    return SplitPlan(tuple(assignments), tuple(excluded))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def register_dataset(
    dataset_dir: str | Path,
    *,
    version: str,
    plan: SplitPlan,
    files: Iterable[str | Path],
    feature_version: str,
    commit: str,
    tables: Mapping[str, Mapping[str, Any]] | None = None,
) -> Mapping[str, Any]:
    """생성 파일과 seed 분할을 manifest에 등록하고 전체 해시를 남긴다."""

    directory = Path(dataset_dir)
    directory.mkdir(parents=True, exist_ok=True)
    file_hashes: dict[str, str] = {}
    for raw in files:
        relative = Path(raw)
        if relative.is_absolute() or ".." in relative.parts or relative.name == "manifest.json":
            raise DatasetError(f"데이터셋 파일 경로가 안전하지 않습니다: {relative}")
        path = directory / relative
        if not path.is_file():
            raise DatasetError(f"데이터셋 파일이 없습니다: {relative}")
        file_hashes[relative.as_posix()] = _sha256_file(path)

    runs = [
        {"run_id": item.run_id, "seed": item.seed, "split": item.split}
        for item in plan.runs
    ]
    base = {
        "version": version,
        "feature_version": feature_version,
        "commit": commit,
        "runs": runs,
        "excluded": list(plan.excluded),
        "files": dict(sorted(file_hashes.items())),
        "tables": {key: dict(value) for key, value in sorted((tables or {}).items())},
    }
    dataset_sha256 = hashlib.sha256(_canonical_json(base)).hexdigest()
    manifest = {**base, "sha256": dataset_sha256}
    (directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def check_dataset(dataset_dir: str | Path) -> Mapping[str, Any]:
    """manifest의 경로·분할·파일 해시·전체 해시를 검증한다."""

    directory = Path(dataset_dir)
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise DatasetError("manifest.json을 읽을 수 없습니다") from exc
    if not isinstance(manifest, dict):
        raise DatasetError("manifest.json의 최상위 값은 객체여야 합니다")

    seen_runs: set[str] = set()
    for item in manifest.get("runs", []):
        if not isinstance(item, Mapping):
            raise DatasetError("manifest runs 항목 형식이 올바르지 않습니다")
        run_id = str(item.get("run_id", ""))
        if not run_id or run_id in seen_runs:
            raise DatasetError(f"manifest run_id가 없거나 중복되었습니다: {run_id}")
        seen_runs.add(run_id)
        if item.get("split") not in {"train", "val"}:
            raise DatasetError(f"학습 manifest에 허용되지 않는 split입니다: {item.get('split')}")
        if int(item.get("seed", -1)) in {901, 902, 903}:
            raise DatasetError("평가 seed가 학습 manifest에 포함되었습니다")

    files = manifest.get("files")
    if not isinstance(files, Mapping):
        raise DatasetError("manifest files가 없습니다")
    for relative_text, expected in files.items():
        relative = Path(str(relative_text))
        if relative.is_absolute() or ".." in relative.parts:
            raise DatasetError(f"manifest 파일 경로가 안전하지 않습니다: {relative}")
        path = directory / relative
        if not path.is_file() or _sha256_file(path) != expected:
            raise DatasetError(f"데이터셋 파일 해시가 다릅니다: {relative}")

    expected_dataset_hash = manifest.get("sha256")
    base = {key: value for key, value in manifest.items() if key != "sha256"}
    actual_dataset_hash = hashlib.sha256(_canonical_json(base)).hexdigest()
    if expected_dataset_hash != actual_dataset_hash:
        raise DatasetError("데이터셋 전체 해시가 다릅니다")
    return manifest


def build_dataset(
    runs_dir: str | Path,
    out_dir: str | Path,
    *,
    version: str | None = None,
    validation_seed: int | None = None,
    commit: str = "unknown",
) -> Mapping[str, Any]:
    """운행 폴더 전체를 세 parquet 표와 manifest로 만든다."""

    try:
        import pandas as pd
    except ImportError as exc:
        raise DatasetError("데이터셋 생성에는 ai/requirements.txt 설치가 필요합니다") from exc
    source = Path(runs_dir)
    target = Path(out_dir)
    run_dirs = sorted(path for path in source.iterdir() if path.is_dir() and (path / "meta.json").is_file())
    if not run_dirs:
        raise DatasetError("meta.json이 있는 운행 폴더가 없습니다")
    runs = [preprocess_run(path) for path in run_dirs]
    plan = plan_seed_splits(runs, validation_seed=validation_seed)
    split_by_run = {item.run_id: item.split for item in plan.runs}
    congestion: list[dict[str, Any]] = []
    battery: list[dict[str, Any]] = []
    anomaly: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for run, directory in zip(runs, run_dirs):
        split = split_by_run.get(run.run_id)
        if split is None:
            continue
        congestion_result = extract_congestion_features(run)
        battery_result = extract_battery_features(run)
        faults, fault_rejected = _read_jsonl(directory / "faults.jsonl")
        anomaly_result = extract_anomaly_features(run, faults=[row for _, row in faults])
        congestion.extend({**asdict(item), "split": split} for item in congestion_result.samples)
        battery.extend({**asdict(item), "split": split} for item in battery_result.samples)
        anomaly.extend({**asdict(item), "split": split} for item in anomaly_result)
        rejected.extend(
            {"run_id": run.run_id, "table": table, **asdict(item)}
            for table, items in (
                ("congestion", congestion_result.rejected),
                ("battery", battery_result.rejected),
            )
            for item in items
        )
        rejected.extend({"run_id": run.run_id, "table": "faults", **asdict(item)} for item in fault_rejected)
    target.mkdir(parents=True, exist_ok=True)
    tables = {"congestion": congestion, "battery": battery, "anomaly": anomaly}
    files = []
    table_meta = {}
    for name, rows in tables.items():
        path = target / f"{name}.parquet"
        frame = pd.DataFrame(rows)
        frame.to_parquet(path, index=False)
        files.append(path.name)
        table_meta[name] = {
            "rows": len(rows),
            "train": sum(row["split"] == "train" for row in rows),
            "val": sum(row["split"] == "val" for row in rows),
            "features": list(frame.columns),
        }
    rejected_path = target / "rejected.json"
    rejected_path.write_text(json.dumps(rejected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    files.append(rejected_path.name)
    return register_dataset(
        target, version=version or target.name, plan=plan, files=files,
        feature_version="v1.5", commit=commit, tables=table_meta,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="AI 학습 데이터셋 생성·검증")
    parser.add_argument("--runs")
    parser.add_argument("--out")
    parser.add_argument("--version")
    parser.add_argument("--validation-seed", type=int)
    parser.add_argument("--commit", default="unknown")
    parser.add_argument("--check")
    args = parser.parse_args()
    if args.check:
        result = check_dataset(args.check)
    else:
        if not args.runs or not args.out:
            parser.error("생성에는 --runs와 --out이 필요합니다")
        result = build_dataset(
            args.runs, args.out, version=args.version,
            validation_seed=args.validation_seed, commit=args.commit,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
