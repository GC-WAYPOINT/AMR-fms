"""FR-S-13 시간 적분. 대기/BUSY를 같은 조회 구간으로 자르고 로봇별 합집합을 쓴다."""
from __future__ import annotations

import math


def union(intervals):
    out = []
    for a, b in sorted(intervals):
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out


def intersect(left, right):
    out, i, j = [], 0, 0
    while i < len(left) and j < len(right):
        a, b = max(left[i][0], right[j][0]), min(left[i][1], right[j][1])
        if a < b:
            out.append((a, b))
        if left[i][1] <= right[j][1]:
            i += 1
        else:
            j += 1
    return out


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def collect(rows, end):
    """robot -> {busy, waiting, online}. 닫힌 대기도 시작 이벤트에서 복원한다.

    예전 wait_end만 있는 기록은 seconds를 쓴다. usage는 기록 시각까지의 seconds 구간이다.
    """
    robots, opened = {}, {}

    def target(robot):
        return robots.setdefault(robot, {"busy": [], "waiting": [], "online": []})

    def wait(event, a, b):
        if event["robot_id"] and event["data"].get("phase") != "approach":
            target(event["robot_id"])["waiting"].append((a, b))

    for event in sorted(rows, key=lambda e: (e["ts"], e.get("id", 0))):
        kind, robot, ts, data = event["kind"], event["robot_id"], event["ts"], event["data"]
        key = (robot, event.get("job_id"))
        if kind == "robot.usage" and robot:
            span = (ts - _number(data.get("seconds")), ts)
            if data.get("status") == "working":
                target(robot)["busy"].append(span)
            if data.get("status") in ("working", "idle", "charging", "manual", "service", "error"):
                target(robot)["online"].append(span)
        elif kind == "traffic.wait":
            previous = opened.pop(key, None)
            if previous:
                wait(previous, previous["ts"], ts)
            opened[key] = event
        elif kind == "traffic.wait_end":
            previous = opened.pop(key, None)
            wait(previous or event, previous["ts"] if previous else ts - _number(data.get("seconds")), ts)
    for event in opened.values():
        wait(event, event["ts"], end)
    return {robot: {key: union(value) for key, value in values.items()} for robot, values in robots.items()}


def measure(intervals, start, end):
    totals, robots = {"busy_seconds": 0.0, "waiting_seconds": 0.0, "online_seconds": 0.0}, {}
    for robot, spans in intervals.items():
        busy = intersect(spans["busy"], [(start, end)])
        waiting = intersect(busy, spans["waiting"])
        values = {"busy_seconds": sum(b-a for a, b in busy),
                  "waiting_seconds": sum(b-a for a, b in waiting),
                  "online_seconds": sum(b-a for a, b in intersect(spans["online"], [(start, end)]))}
        robots[robot] = values
        for key, value in values.items():
            totals[key] += value

    def finish(values):
        return {**{key: round(value, 4) for key, value in values.items()},
                "wait_ratio": round(values["waiting_seconds"] / values["busy_seconds"], 6)
                if values["busy_seconds"] else None}

    return finish(totals), {robot: finish(values) for robot, values in robots.items()}
