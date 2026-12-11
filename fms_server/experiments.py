"""실험 시나리오 (FR-A-18, TB-19 experiment_scenario, FL-05 YAML).

시나리오는 실험 러너가 읽는 YAML 원문 그대로 저장한다 (yaml_text + sha256). 검색·목록용으로
name·map_id·cond·robot_count·duration_sec·seeds 열을 YAML 에서 뽑아 같이 둔다.

검증 (`validate_yaml`):
  1) YAML 파싱 (문법 오류는 그 줄)
  2) 스키마: 모르는 키, 필수 키, 타입, 값 범위, 비율 합 — 오류마다 YAML 줄 번호를 붙인다
  3) 맵 존재: `map_id` 는 맵 UUID 또는 표시 이름. `site_id` 가 있으면 그 현장에서만 찾는다.
     이름이 여러 현장에 있으면 `site_id` 를 요구한다. 저장 열 map_id 에는 찾은 UUID 를 넣는다.

`cond`(실험 조건 ①~⑤, DATA, TUNE)는 YAML 의 `cond` 키로 정한다. 없으면 이름에서 고른다:
`cond4-r10` → '4', `data-…` → 'DATA', `tune-…` → 'TUNE'. 둘 다 없으면 오류.

DB 는 `AppDb`(fms.db) 를 쓴다. 맵 확인(SiteRegistry)은 트랜잭션 밖에서 먼저 한다 (AppDb.lock 이 가장 안쪽 락).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Optional

import yaml

from fms_server.appdb import iso

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,49}$")   # TB-19 name VARCHAR(50)
CONDS = ("1", "2", "3", "4", "5", "DATA", "TUNE")
ALLOCATORS = ("GREEDY", "COST", "OPT")
TRAFFIC = ("NONE", "ZONE", "RESERVATION")
MISSION_TYPES = ("SUPPLY", "RETRIEVE", "RETURN", "EXCHANGE")
ARRIVALS = ("poisson", "uniform", "fixed")
FAULT_TYPES = ("SPEED_DEGRADE", "BATTERY_DRAIN", "POSE_NOISE", "STALL", "FATAL")
MAX_ROBOTS = 50
MAX_SEEDS = 100

TOP_KEYS = {"name", "site_id", "map_id", "cond", "robots", "duration_sec", "warmup_sec", "seeds", "allocator",
            "traffic_control", "ai", "inventory", "missions", "robot", "faults", "description"}
REQUIRED = ("name", "map_id", "robots", "duration_sec", "seeds")


class ScenarioError(ValueError):
    """시나리오 YAML 오류 (ERR-2008). errors = [{line, field, reason}]"""

    def __init__(self, errors: list[dict]):
        self.errors = errors
        first = errors[0]
        where = f"{first['line']}번째 줄: " if first.get("line") else ""
        super().__init__(where + first["reason"])


class ScenarioNotFound(LookupError):
    pass


class ScenarioConflict(RuntimeError):
    """이름 중복 (ERR-3007) 또는 실행 기록이 있어 삭제 불가 (ERR-4003)."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass
class Validated:
    data: dict
    name: str
    map_id: str            # 찾은 맵 UUID (맵 확인을 건너뛰면 YAML 값 그대로)
    site_id: Optional[str]
    cond: str
    robot_count: int
    duration_sec: int
    seeds: list[int]
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {"name": self.name, "site_id": self.site_id, "map_id": self.map_id, "cond": self.cond,
                "robot_count": self.robot_count, "duration_sec": self.duration_sec, "seeds": self.seeds}


# -- YAML 줄 번호 --------------------------------------------------------------

def _line_index(node, path=(), out=None) -> dict[tuple, int]:
    """compose 한 노드 트리에서 경로(키·인덱스 튜플) → 1부터 센 줄 번호."""
    out = {} if out is None else out
    out.setdefault(path, node.start_mark.line + 1)
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            k = key.value if isinstance(key, yaml.ScalarNode) else str(key.value)
            out[path + (k,)] = key.start_mark.line + 1
            _line_index(value, path + (k,), out)
    elif isinstance(node, yaml.SequenceNode):
        for i, item in enumerate(node.value):
            _line_index(item, path + (i,), out)
    return out


class _Checker:
    def __init__(self, lines: dict[tuple, int]):
        self.lines = lines
        self.errors: list[dict] = []

    def line(self, path: tuple) -> Optional[int]:
        while path and path not in self.lines:
            path = path[:-1]
        return self.lines.get(path)

    def fail(self, path: tuple, reason: str) -> None:
        self.errors.append({"line": self.line(path), "field": ".".join(str(p) for p in path) or None,
                            "reason": reason})

    def int_(self, data: dict, key: str, path: tuple, lo: int, hi: int, required=False) -> Optional[int]:
        if key not in data:
            if required:
                self.fail(path, f"{key} 가 필요하다")
            return None
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int):
            self.fail(path + (key,), f"{key} 는 정수여야 한다 (받은 값: {value!r})")
            return None
        if not lo <= value <= hi:
            self.fail(path + (key,), f"{key} 는 {lo}~{hi} 이어야 한다 (받은 값: {value})")
            return None
        return value

    def num(self, data: dict, key: str, path: tuple, lo: float, hi: float) -> Optional[float]:
        if key not in data:
            return None
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            self.fail(path + (key,), f"{key} 는 숫자여야 한다 (받은 값: {value!r})")
            return None
        if not lo <= value <= hi:
            self.fail(path + (key,), f"{key} 는 {lo:g}~{hi:g} 이어야 한다 (받은 값: {value})")
            return None
        return float(value)

    def enum(self, data: dict, key: str, path: tuple, choices) -> Optional[str]:
        if key not in data:
            return None
        value = data[key]
        if value not in choices:
            self.fail(path + (key,), f"{key} 는 {' · '.join(choices)} 중 하나여야 한다 (받은 값: {value!r})")
            return None
        return value

    def bool_(self, data: dict, key: str, path: tuple) -> None:
        if key in data and not isinstance(data[key], bool):
            self.fail(path + (key,), f"{key} 는 true/false 여야 한다 (받은 값: {data[key]!r})")

    def mapping(self, data: dict, key: str, path: tuple, allowed: set) -> Optional[dict]:
        if key not in data or data[key] is None:
            return None
        value = data[key]
        if not isinstance(value, dict):
            self.fail(path + (key,), f"{key} 는 키: 값 묶음이어야 한다")
            return None
        for k in value:
            if k not in allowed:
                self.fail(path + (key, k), f"{key} 에 모르는 키 '{k}' (가능: {', '.join(sorted(allowed))})")
        return value

    def ratios(self, value: Any, path: tuple, label: str, keys=None, length=None) -> None:
        items = list(value.values()) if isinstance(value, dict) else value
        if not isinstance(items, list) or not items:
            self.fail(path, f"{label} 는 비율 목록이어야 한다")
            return
        if keys is not None:
            for k in value:
                if k not in keys:
                    self.fail(path + (k,), f"{label} 에 모르는 유형 '{k}' (가능: {' · '.join(keys)})")
        if length is not None and len(items) != length:
            self.fail(path, f"{label} 는 {length}개여야 한다 (받은 개수: {len(items)})")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in items):
            self.fail(path, f"{label} 의 값은 0 이상 숫자여야 한다")
            return
        if abs(sum(items) - 1.0) > 0.01:
            self.fail(path, f"{label} 의 합은 1 이어야 한다 (지금 {sum(items):g})")


def _infer_cond(name: str) -> Optional[str]:
    low = name.lower()
    m = re.match(r"^cond([1-5])(?![0-9])", low)
    if m:
        return m.group(1)
    if low.startswith("data"):
        return "DATA"
    if low.startswith("tune"):
        return "TUNE"
    return None


MAX_YAML_CHARS = 256 * 1024


def validate_yaml(text: str, registry=None) -> Validated:
    """FL-05 YAML 을 검증한다. 오류가 하나라도 있으면 ScenarioError (모든 오류를 줄 번호와 함께)."""
    if not isinstance(text, str) or not text.strip():
        raise ScenarioError([{"line": None, "field": None, "reason": "YAML 이 비어 있다"}])
    if len(text) > MAX_YAML_CHARS:
        raise ScenarioError([{"line": None, "field": None, "reason": f"YAML 이 너무 크다 ({len(text):,}자, 상한 {MAX_YAML_CHARS:,}자)"}])
    try:
        # 별칭(*a)은 시나리오에 필요 없고, 별칭 폭탄(billion laughs)은 펼치는 데 끝이 없다 (QA D-08): 펼치기 전에 거절
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.AliasEvent):
                raise ScenarioError([{"line": event.start_mark.line + 1, "field": None,
                                      "reason": "YAML 별칭(*이름)은 쓸 수 없다. 값을 직접 적는다"}])
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        reason = getattr(exc, "problem", None) or str(exc)
        raise ScenarioError([{"line": mark.line + 1 if mark else None, "field": None,
                              "reason": f"YAML 문법 오류: {reason}"}]) from None
    if not isinstance(data, dict) or root is None:
        raise ScenarioError([{"line": 1, "field": None, "reason": "최상위는 키: 값 묶음이어야 한다"}])
    c = _Checker(_line_index(root))
    P = ()

    for key in data:
        if key not in TOP_KEYS:
            c.fail((key,), f"모르는 키 '{key}'")
    for key in REQUIRED:
        if key not in data:
            c.fail(P, f"{key} 가 필요하다")

    name = data.get("name")
    if "name" in data and (not isinstance(name, str) or not NAME_RE.match(name)):
        c.fail(("name",), "name 은 영문·숫자로 시작하는 50자 이하 (영문·숫자·_ . -) 이어야 한다")
        name = None
    for key in ("map_id", "site_id", "inventory", "description"):
        if key in data and (not isinstance(data[key], str) or not data[key].strip()):
            c.fail((key,), f"{key} 는 빈 문자열이 아닌 문자열이어야 한다")
    if isinstance(data.get("inventory"), str) and not data["inventory"].lower().endswith(".csv"):
        c.fail(("inventory",), "inventory 는 초기 재고 CSV 파일 이름이어야 한다 (FL-11)")

    robots = c.int_(data, "robots", P, 1, MAX_ROBOTS)
    duration = c.int_(data, "duration_sec", P, 60, 86400)
    if duration is not None:
        c.int_(data, "warmup_sec", P, 0, duration - 1)

    seeds: list[int] = []
    if "seeds" in data:
        raw = data["seeds"]
        if isinstance(raw, int) and not isinstance(raw, bool):
            raw = [raw]
        if not isinstance(raw, list) or not raw:
            c.fail(("seeds",), "seeds 는 정수 목록이어야 한다 (예: [901, 902, 903])")
        elif len(raw) > MAX_SEEDS:
            c.fail(("seeds",), f"seeds 는 {MAX_SEEDS}개 이하여야 한다")
        else:
            for i, s in enumerate(raw):
                if isinstance(s, bool) or not isinstance(s, int) or not 0 <= s <= 2**31 - 1:
                    c.fail(("seeds", i), f"seed 는 0~{2**31 - 1} 정수여야 한다 (받은 값: {s!r})")
            if len(set(map(str, raw))) != len(raw):
                c.fail(("seeds",), "seeds 에 같은 값이 있다")
            seeds = [s for s in raw if isinstance(s, int) and not isinstance(s, bool)]

    cond = data.get("cond")
    if cond is not None:
        cond = str(cond).upper()
        if cond not in CONDS:
            c.fail(("cond",), f"cond 는 {' · '.join(CONDS)} 중 하나여야 한다 (받은 값: {data['cond']!r})")
            cond = None
    elif name:
        cond = _infer_cond(name)
        if cond is None:
            c.fail(("name",), "cond 를 정해야 한다 — cond: 1~5·DATA·TUNE 키를 넣거나 이름을 cond4-… / data-… / tune-… 로")

    c.enum(data, "allocator", P, ALLOCATORS)
    c.enum(data, "traffic_control", P, TRAFFIC)
    ai = c.mapping(data, "ai", P, {"congestion", "battery", "anomaly"})
    if ai:
        for k in ai:
            c.bool_(ai, k, ("ai",))

    missions = c.mapping(data, "missions", P,
                         {"arrival", "rate_per_hour", "mix", "stations", "priority_dist", "due_sec"})
    if missions:
        M = ("missions",)
        c.enum(missions, "arrival", M, ARRIVALS)
        c.num(missions, "rate_per_hour", M, 0.1, 10000)
        if "mix" in missions:
            c.ratios(missions["mix"], M + ("mix",), "missions.mix", keys=MISSION_TYPES)
            if not isinstance(missions["mix"], dict):
                c.fail(M + ("mix",), "missions.mix 는 {유형: 비율} 묶음이어야 한다")
        if "priority_dist" in missions:
            c.ratios(missions["priority_dist"], M + ("priority_dist",), "missions.priority_dist", length=5)
        if "stations" in missions:
            st = missions["stations"]
            if not isinstance(st, list) or not st or not all(isinstance(s, str) and s for s in st):
                c.fail(M + ("stations",), "missions.stations 는 location 이름 목록이어야 한다")
        if "due_sec" in missions:
            due = missions["due_sec"]
            if (not isinstance(due, list) or len(due) != 2
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in due)
                    or not 0 < due[0] <= due[1]):
                c.fail(M + ("due_sec",), "missions.due_sec 는 [최소, 최대] 초 (0 < 최소 ≤ 최대) 여야 한다")

    robot = c.mapping(data, "robot", P, {"speed_noise_pct", "speed_noise", "dynamic_obstacles", "path_refine"})
    if robot:
        R = ("robot",)
        c.num(robot, "speed_noise_pct", R, 0, 50)
        c.num(robot, "speed_noise", R, 0, 0.5)      # 화면 예시의 비율 표기 (0.05 = 5%)
        c.bool_(robot, "dynamic_obstacles", R)
        c.bool_(robot, "path_refine", R)

    if "faults" in data and data["faults"] is not None:
        faults = data["faults"]
        if not isinstance(faults, list):
            c.fail(("faults",), "faults 는 장애 주입 계획 목록이어야 한다")
        else:
            for i, f in enumerate(faults):
                F = ("faults", i)
                if not isinstance(f, dict):
                    c.fail(F, "장애 주입 항목은 키: 값 묶음이어야 한다")
                    continue
                for k in f:
                    if k not in {"at_sec", "robot", "fault", "params", "duration_sec"}:
                        c.fail(F + (k,), f"장애 주입 항목에 모르는 키 '{k}'")
                if "fault" not in f:
                    c.fail(F, "fault 가 필요하다")
                c.enum(f, "fault", F, FAULT_TYPES)
                if "at_sec" not in f:
                    c.fail(F, "at_sec 가 필요하다")
                c.num(f, "at_sec", F, 0, duration or 86400)
                c.num(f, "duration_sec", F, 0, 86400)
                if "robot" in f and not isinstance(f["robot"], str):
                    c.fail(F + ("robot",), "robot 은 로봇 ID 문자열이어야 한다")
                if "params" in f and not isinstance(f["params"], dict):
                    c.fail(F + ("params",), "params 는 키: 값 묶음이어야 한다")

    warnings: list[str] = []
    map_id = data.get("map_id") if isinstance(data.get("map_id"), str) else None
    site_id = data.get("site_id") if isinstance(data.get("site_id"), str) else None
    if registry is not None and map_id:
        resolved = _resolve_map(registry, map_id, site_id, c)
        if resolved:
            site_id, map_id = resolved
    elif registry is None:
        warnings.append("맵 존재 확인을 건너뛰었다")

    if c.errors:
        raise ScenarioError(c.errors)
    return Validated(data=data, name=name, map_id=map_id, site_id=site_id, cond=cond, robot_count=robots,
                     duration_sec=duration, seeds=seeds, warnings=warnings)


def _resolve_map(registry, map_ref: str, site_id: Optional[str], c: _Checker) -> Optional[tuple[str, str]]:
    from fms_server.sites import SiteNotFound
    if site_id:
        try:
            sites = [registry.get_site(site_id)]
        except SiteNotFound:
            c.fail(("site_id",), f"현장 '{site_id}' 이(가) 없다")
            return None
    else:
        sites = registry.list_sites()
    found = []
    for site in sites:
        for m in registry.map_store(site.site_id).list_maps():
            if map_ref in (m.map_id, m.name):
                found.append((site.site_id, m.map_id))
    if not found:
        where = f"현장 '{site_id}' 에" if site_id else "어느 현장에도"
        c.fail(("map_id",), f"맵 '{map_ref}' 이(가) {where} 없다")
        return None
    if len(found) > 1:
        c.fail(("map_id",), f"맵 '{map_ref}' 이(가) 여러 현장에 있다 ({', '.join(s for s, _ in found)}) — site_id 를 넣어라")
        return None
    return found[0]


# -- 저장 (TB-19) ---------------------------------------------------------------

_COLUMNS = ("scenario_id, name, map_id, cond, robot_count, duration_sec, seeds, yaml_text, yaml_sha256, "
            "created_by, created_at, updated_at")


def _row(r: sqlite3.Row) -> dict:
    return {"scenario_id": r["scenario_id"], "name": r["name"], "map_id": r["map_id"], "cond": r["cond"],
            "robot_count": r["robot_count"], "duration_sec": r["duration_sec"], "seeds": json.loads(r["seeds"]),
            "yaml": r["yaml_text"], "sha256": r["yaml_sha256"], "created_by": r["created_by"],
            "created_at": iso(r["created_at"]), "updated_at": iso(r["updated_at"])}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ScenarioStore:
    def __init__(self, db) -> None:
        self.db = db

    def list(self, name: Optional[str] = None) -> list[dict]:
        if name:
            rows = self.db.query(f"SELECT {_COLUMNS} FROM experiment_scenario WHERE name = ?", (name,))
        else:
            rows = self.db.query(f"SELECT {_COLUMNS} FROM experiment_scenario ORDER BY updated_at DESC, scenario_id DESC")
        return [_row(r) for r in rows]

    def get(self, scenario_id: int) -> dict:
        rows = self.db.query(f"SELECT {_COLUMNS} FROM experiment_scenario WHERE scenario_id = ?", (scenario_id,))
        if not rows:
            raise ScenarioNotFound(f"시나리오 {scenario_id} 이(가) 없다")
        return _row(rows[0])

    def create(self, v: Validated, text: str, created_by: Optional[int] = None) -> dict:
        try:
            with self.db.transaction() as db:
                cur = db.execute(
                    "INSERT INTO experiment_scenario(name, map_id, cond, robot_count, duration_sec, seeds, yaml_text, "
                    "yaml_sha256, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
                    (v.name, v.map_id, v.cond, v.robot_count, v.duration_sec, json.dumps(v.seeds), text, _sha(text),
                     created_by))
                scenario_id = cur.lastrowid
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                raise ScenarioConflict("ERR-3007", f"시나리오 이름 '{v.name}' 이(가) 이미 있다") from None
            raise
        return self.get(scenario_id)

    def update(self, scenario_id: int, v: Validated, text: str) -> dict:
        try:
            with self.db.transaction() as db:
                cur = db.execute(
                    "UPDATE experiment_scenario SET name=?, map_id=?, cond=?, robot_count=?, duration_sec=?, seeds=?, "
                    "yaml_text=?, yaml_sha256=? WHERE scenario_id=?",   # updated_at 은 트리거가 갱신
                    (v.name, v.map_id, v.cond, v.robot_count, v.duration_sec, json.dumps(v.seeds), text, _sha(text),
                     scenario_id))
                if cur.rowcount == 0:
                    raise ScenarioNotFound(f"시나리오 {scenario_id} 이(가) 없다")
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                raise ScenarioConflict("ERR-3007", f"시나리오 이름 '{v.name}' 이(가) 이미 있다") from None
            raise
        return self.get(scenario_id)

    def delete(self, scenario_id: int) -> None:
        with self.db.transaction() as db:
            if db.execute("SELECT 1 FROM experiment_scenario WHERE scenario_id = ?", (scenario_id,)).fetchone() is None:
                raise ScenarioNotFound(f"시나리오 {scenario_id} 이(가) 없다")
            runs = db.execute("SELECT COUNT(*) FROM experiment_run WHERE scenario_id = ?", (scenario_id,)).fetchone()[0]
            studies = db.execute("SELECT COUNT(*) FROM tuning_study WHERE scenario_id = ?", (scenario_id,)).fetchone()[0]
            if runs or studies:
                raise ScenarioConflict("ERR-4003", f"실행 기록 {runs}건·튜닝 {studies}건이 이 시나리오를 참조해 삭제할 수 없다")
            db.execute("DELETE FROM experiment_scenario WHERE scenario_id = ?", (scenario_id,))


def run_command(name: str, seeds: list[int], fms_url: str) -> str:
    """[실행 명령 복사] 용 러너 CLI 명령 (설계서 그림 6.50). 러너는 AMR-simulator experiments/runner.py (SIM-12) 이고
    리포 루트에서 실행한다. 러너는 이 FMS 에서 시나리오를 이름으로 받아 격리 FMS·로봇으로 돌린다."""
    seed = seeds[0] if seeds else 0
    return f".venv/bin/python experiments/runner.py run --scenario {name} --seed {seed} --fms {fms_url}"
