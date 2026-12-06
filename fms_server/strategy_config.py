"""운영 규칙·정책 설정 (FR-A-23, 설계서 TB-30 strategy_config · API-084·085).

현장마다 활성 행 하나(`is_active=1`). 바꿀 때마다 새 행을 넣고 이전 행을 비활성으로 돌려 이력을 남긴다.
행이 없으면 스키마 기본값을 쓴다 (`DEFAULTS`).

지금 동작에 반영되는 값:
- on_predecessor_failed: 선행 작업 최종 실패·취소 시 후속 처리 (HOLD 운영자 확인 / CASCADE_CANCEL 연쇄 취소, FR-S-20)
  — 작업 선후관계와 미션 상태(ON_HOLD·FAILED)가 같이 따른다.
- pending_retry_sec: PENDING 미션 재분해 주기 (FR-S-18).
- allocator·w_*·default_max_inbound: 작업 할당 전략 (FR-S-04, `allocation`). 동시 접근 상한은 전략과 상관없이 적용 (FR-S-24).
- topk·use_ai_congestion·congestion_lambda: COST 후보 수 상한, AI 대기 가산 사용·배율 (FR-A-12, `strategy`).
- integrated_cost·dry_run_budget_ms: 통합 비용 (FR-S-22, COST·OPT 이고 RESERVATION 맵일 때). exclude_anomaly_robots(AI-3)는 저장만 한다. traffic_control·lookahead_nodes·
  safety_margin_sec 는 맵별 교통 설정(`PUT .../maps/{map_id}/traffic`)이 없는 맵의 기본값으로 쓴다 (#37, `traffic_defaults`).
  RESERVATION 은 작업용 로드맵이 있는 맵에만 적용된다. deadlock_*는 저장만 한다.
- preassign·reassign_*·opt_period_sec: 사전 배정·재배치 (FR-S-21, COST·OPT 일 때만).
- opt_limit_sec: OPT 풀이 제한 시간 (FR-S-23, `allocator_opt.solve`).
"""
from __future__ import annotations

import time
from typing import Optional

from fms_server.appdb import AppDb

# 설계서 API-085 범위. (최소, 최대) 또는 허용값.
DISPATCH_RULES = {
    "preassign": bool,
    "reassign_threshold_pct": (5, 50),
    "reassign_max": (0, 5),
    "reassign_lock_sec": (0, 10),
    "opt_period_sec": (2, 30),
    "opt_limit_sec": (0.2, 3),
    "default_max_inbound": (1, 5),
    "on_predecessor_failed": ("HOLD", "CASCADE_CANCEL"),
    "pending_retry_sec": (5, 60),
}
INT_FIELDS = {"reassign_max", "default_max_inbound", "pending_retry_sec"}
DEFAULTS = {"allocator": "GREEDY", "preassign": True, "reassign_threshold_pct": 10.0, "reassign_max": 2,
            "reassign_lock_sec": 2.0, "opt_period_sec": 5.0, "opt_limit_sec": 1.0, "default_max_inbound": 2,
            "on_predecessor_failed": "HOLD", "pending_retry_sec": 10}
# 할당·트래픽 정책 (FR-A-12, 설계서 API-080·081). weights 는 w_* 열로 펼쳐 저장한다.
STRATEGY_RULES = {
    "allocator": ("GREEDY", "COST", "OPT"),
    "integrated_cost": bool,
    "topk": (1, 10),
    "dry_run_budget_ms": (50, 5000),
    "use_ai_congestion": bool,
    "congestion_lambda": (0, 10),
    "exclude_anomaly_robots": bool,
    "traffic_control": ("ZONE", "RESERVATION", "NONE"),
    "lookahead_nodes": (1, 5),
    "safety_margin_sec": (0, 3),
    "deadlock_check_sec": (1, 10),
    "deadlock_alert_sec": (5, 600),
}
WEIGHT_KEYS = ("travel", "wait", "battery", "congestion", "due")
WEIGHT_RANGE = (0, 10)
STRATEGY_INT = {"topk", "dry_run_budget_ms", "lookahead_nodes", "deadlock_check_sec", "deadlock_alert_sec"}
STRATEGY_DEFAULTS = {"allocator": "GREEDY", "integrated_cost": True, "topk": 5, "dry_run_budget_ms": 300,
                     "use_ai_congestion": False, "congestion_lambda": 0.8, "exclude_anomaly_robots": False,
                     "traffic_control": "ZONE", "lookahead_nodes": 3, "safety_margin_sec": 0.5,
                     "deadlock_check_sec": 1, "deadlock_alert_sec": 30}
WEIGHT_DEFAULTS = {"travel": 1.0, "wait": 0.5, "battery": 0.8, "congestion": 0.6, "due": 1.2}
BOOL_COLUMNS = {"preassign", "integrated_cost", "use_ai_congestion", "exclude_anomaly_robots"}
PLAN_KEYS = ("preassign", "reassign_threshold_pct", "reassign_max", "reassign_lock_sec", "opt_period_sec",
             "opt_limit_sec")   # FR-S-21 · FR-S-23
CACHE_SEC = 1.0   # 배정 루프에서 자주 읽는다. 바꾸면 캐시를 지운다.


class StrategyConfigError(ValueError):
    """범위 밖 값 (422, 설계서 ERR-2003)."""


class StrategyConfigConflict(RuntimeError):
    """실험 실행 중이라 정책을 바꿀 수 없다 (409, 설계서 ERR-4008)."""


def _check(rules: dict, ints: set, values: dict) -> None:
    unknown = set(values) - set(rules)
    if unknown:
        raise StrategyConfigError(f"알 수 없는 항목: {', '.join(sorted(unknown))}")
    for key, value in values.items():
        rule = rules[key]
        if rule is bool:
            if not isinstance(value, bool):
                raise StrategyConfigError(f"{key} 는 true/false")
        elif isinstance(rule[0], str):
            if value not in rule:
                raise StrategyConfigError(f"{key} 는 {' | '.join(rule)}")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not rule[0] <= value <= rule[1]:
                raise StrategyConfigError(f"{key} 는 {rule[0]}~{rule[1]}")
            if key in ints and value != int(value):
                raise StrategyConfigError(f"{key} 는 정수")


class StrategyConfig:
    def __init__(self, db: AppDb) -> None:
        self._db = db
        self._cache: dict[str, tuple[float, dict]] = {}

    def dispatch(self, site_id: str) -> dict:
        """현장의 운영 규칙 (활성 행, 없으면 기본값) + updated_at·updated_by."""
        hit = self._cache.get(site_id)
        now = time.monotonic()
        if hit is not None and now - hit[0] < CACHE_SEC:
            return dict(hit[1])
        rows = self._db.query("SELECT * FROM strategy_config WHERE site_id = ? AND is_active = 1"
                              " ORDER BY config_id DESC LIMIT 1", (site_id,))
        out = dict(DEFAULTS)
        out["updated_at"] = out["updated_by"] = None
        if rows:
            row = dict(rows[0])
            for key in DISPATCH_RULES:
                out[key] = bool(row[key]) if DISPATCH_RULES[key] is bool else row[key]
            out["allocator"] = row["allocator"]
            out["updated_at"], out["updated_by"] = row["created_at"], row["updated_by"]
        self._cache[site_id] = (now, out)
        return dict(out)

    def update_dispatch(self, site_id: str, values: dict, user_id: Optional[int] = None) -> dict:
        """주어진 값만 바꾼다 (나머지는 지금 값). 범위 밖이면 StrategyConfigError, 아무것도 바꾸지 않는다."""
        _check(DISPATCH_RULES, INT_FIELDS, values)
        if self.experiment_running():
            raise StrategyConfigConflict("실험 실행 중에는 정책을 바꿀 수 없다")
        self._write(site_id, {k: int(v) if k in INT_FIELDS else v for k, v in values.items()}, user_id)
        return self.dispatch(site_id)

    def _write(self, site_id: str, columns: dict, user_id: Optional[int], source: Optional[str] = None) -> None:
        """활성 행을 복사해 columns 만 바꾼 새 활성 행을 넣는다 (이전 행은 비활성 = 이력)."""
        with self._db.transaction() as conn:
            row = conn.execute("SELECT * FROM strategy_config WHERE site_id = ? AND is_active = 1"
                               " ORDER BY config_id DESC LIMIT 1", (site_id,)).fetchone()
            if row is None:
                base = {"allocator": DEFAULTS["allocator"]}   # 나머지 열은 스키마 기본값
            else:
                # 다른 정책 항목(가중치·교통 등)은 이전 행 그대로 가져간다
                base = {k: row[k] for k in row.keys()
                        if k not in ("config_id", "site_id", "is_active", "updated_by", "created_at")}
            base.update(columns)
            if any(k.startswith("w_") for k in columns):
                base["source"] = source   # 가중치 출처 (튜닝 ID). 가중치를 바꿀 때만 갈아 쓴다
            for key in BOOL_COLUMNS & set(base):
                base[key] = int(bool(base[key]))
            conn.execute("UPDATE strategy_config SET is_active = 0 WHERE site_id = ? AND is_active = 1", (site_id,))
            columns = ["site_id", "is_active", "updated_by", *base]
            conn.execute(f"INSERT INTO strategy_config ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                         [site_id, 1, user_id, *base.values()])
        self._cache.clear()

    def experiment_running(self) -> bool:
        rows = self._db.query("SELECT COUNT(*) FROM experiment_run WHERE status IN ('RUNNING', 'STOP_REQUESTED')")
        return bool(rows and rows[0][0])

    def strategy(self, site_id: str) -> dict:
        """할당·트래픽 정책 (API-080): API-081 본문과 같은 구조 + updated_at·updated_by."""
        rows = self._db.query("SELECT * FROM strategy_config WHERE site_id = ? AND is_active = 1"
                              " ORDER BY config_id DESC LIMIT 1", (site_id,))
        out = dict(STRATEGY_DEFAULTS)
        out["weights"] = dict(WEIGHT_DEFAULTS)
        out["source"] = out["updated_at"] = out["updated_by"] = None
        if rows:
            row = dict(rows[0])
            for key, rule in STRATEGY_RULES.items():
                out[key] = bool(row[key]) if rule is bool else row[key]
            out["weights"] = {k: row["w_" + k] for k in WEIGHT_KEYS}
            out["source"], out["updated_at"], out["updated_by"] = row["source"], row["created_at"], row["updated_by"]
        return out

    def update_strategy(self, site_id: str, values: dict, user_id: Optional[int] = None,
                        source: Optional[str] = None) -> dict:
        """주어진 항목만 바꾼다 (weights 는 준 항목만). 범위 밖 422, 실험 실행 중 409."""
        values = dict(values)
        weights = values.pop("weights", None)
        _check(STRATEGY_RULES, STRATEGY_INT, values)
        columns = {k: int(v) if k in STRATEGY_INT else v for k, v in values.items()}
        if weights is not None:
            if not isinstance(weights, dict):
                raise StrategyConfigError("weights 는 객체")
            unknown = set(weights) - set(WEIGHT_KEYS)
            if unknown:
                raise StrategyConfigError(f"알 수 없는 가중치: {', '.join(sorted(unknown))}")
            for key, value in weights.items():
                if (isinstance(value, bool) or not isinstance(value, (int, float))
                        or not WEIGHT_RANGE[0] <= value <= WEIGHT_RANGE[1]):
                    raise StrategyConfigError(f"weights.{key} 는 {WEIGHT_RANGE[0]}~{WEIGHT_RANGE[1]}")
                columns["w_" + key] = float(value)
        if self.experiment_running():
            raise StrategyConfigConflict("실험 실행 중에는 정책을 바꿀 수 없다")
        self._write(site_id, columns, user_id, source)
        return self.strategy(site_id)

    TRAFFIC_KEYS = ("traffic_control", "lookahead_nodes", "safety_margin_sec")

    def traffic_defaults(self, site_id: str) -> dict:
        """현장 정책의 교통 항목 (#37). 맵별 교통 설정이 없는 항목의 기본값으로만 쓴다. 저장한 정책이 없으면 {}."""
        hit = self._cache.get(("traffic", site_id))
        now = time.monotonic()
        if hit is not None and now - hit[0] < CACHE_SEC:
            return dict(hit[1])
        rows = self._db.query("SELECT traffic_control, lookahead_nodes, safety_margin_sec FROM strategy_config"
                              " WHERE site_id = ? AND is_active = 1 ORDER BY config_id DESC LIMIT 1", (site_id,))
        out = {k: v for k, v in dict(rows[0]).items() if v is not None} if rows else {}
        self._cache[("traffic", site_id)] = (now, out)
        return dict(out)

    def allocation(self, site_id: str) -> dict:
        """작업 할당 전략 (FR-S-04): {allocator, weights{w_*}, topk, default_max_inbound, configured}.

        행이 없으면 스키마 기본값(GREEDY). 값 변경 API 는 할당·트래픽 정책 설정(FR-A-12, #37) 범위다.
        """
        hit = self._cache.get(("alloc", site_id))
        now = time.monotonic()
        if hit is not None and now - hit[0] < CACHE_SEC:
            return dict(hit[1])
        rows = self._db.query("SELECT allocator, w_travel, w_wait, w_battery, w_congestion, w_due, topk,"
                              " default_max_inbound, use_ai_congestion, congestion_lambda, preassign,"
                              " reassign_threshold_pct, reassign_max, reassign_lock_sec, opt_period_sec, opt_limit_sec, integrated_cost,"
                              " dry_run_budget_ms FROM strategy_config WHERE site_id = ? AND is_active = 1"
                              " ORDER BY config_id DESC LIMIT 1", (site_id,))
        out = {"allocator": DEFAULTS["allocator"], "weights": {}, "topk": 5,
               "default_max_inbound": DEFAULTS["default_max_inbound"], "use_ai_congestion": False,
               "congestion_lambda": 0.8, "configured": False,
               "integrated_cost": STRATEGY_DEFAULTS["integrated_cost"],
               "dry_run_budget_ms": STRATEGY_DEFAULTS["dry_run_budget_ms"]}
        out.update({k: DEFAULTS[k] for k in PLAN_KEYS})
        if rows:
            row = dict(rows[0])
            out = {"allocator": row["allocator"], "topk": row["topk"],
                   "weights": {k: row[k] for k in ("w_travel", "w_wait", "w_battery", "w_congestion", "w_due")},
                   "default_max_inbound": row["default_max_inbound"],
                   "use_ai_congestion": bool(row["use_ai_congestion"]), "congestion_lambda": row["congestion_lambda"],
                   "configured": True, "integrated_cost": bool(row["integrated_cost"]),
                   "dry_run_budget_ms": row["dry_run_budget_ms"]}
            out.update({k: bool(row[k]) if k == "preassign" else row[k] for k in PLAN_KEYS})
        self._cache[("alloc", site_id)] = (now, out)
        return dict(out)

    def predecessor_policy(self, site_id: str) -> Optional[str]:
        """설정한 적이 있으면 그 값, 없으면 None (호출자가 모듈 기본값 task.DEPENDENCY_FAILURE_POLICY 를 쓴다)."""
        values = self.dispatch(site_id)
        return values["on_predecessor_failed"] if values["updated_at"] is not None else None
