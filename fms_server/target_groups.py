"""목적지 묶음 (FR-S-15 오더 분산).

작업 명령의 target 에 ``group:<묶음 이름>`` 을 쓰면 그 묶음의 location 중 하나로 간다. 작업을 만들 때는 첫 번째
location 을 임시로 넣고(좌표·검증이 그대로 돌게), 로봇에 배정할 때 경로 정책(route_policy)에 따라 다시 고른다
(JobCoordinator._bind_targets): distance 는 진행 중 작업이 적은 곳 -> 가까운 곳, rule/ai 는 주행 시간 + 지나는 존의
예상 대기(규칙 또는 AI 혼잡 모델)가 가장 작은 곳. 동시 접근 상한이 찬 곳은 고르지 않는다.

영속화: ``{data_root}/sites/{site_id}/target_groups.json`` = ``{"groups": {"하차A": ["하차칸 1", ...]}}``.
API: GET/PUT /api/v1/sites/{site_id}/target-groups.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

PREFIX = "group:"
FILE = "target_groups.json"


class TargetGroupError(ValueError):
    pass


def group_name(target) -> str | None:
    """target 이 묶음이면 묶음 이름, 아니면 None."""
    if isinstance(target, str) and target.startswith(PREFIX):
        return target[len(PREFIX):].strip() or None
    return None


class TargetGroups:
    def __init__(self, data_root) -> None:
        self.root = Path(data_root) / "sites"
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict]] = {}

    def _path(self, site_id: str) -> Path:
        return self.root / site_id / FILE

    def groups(self, site_id: str) -> dict[str, list[str]]:
        path = self._path(site_id)
        try:
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            return {}
        with self._lock:
            cached = self._cache.get(site_id)
            if cached and cached[0] == mtime:
                return cached[1]
            data = json.loads(path.read_text(encoding="utf-8")).get("groups", {})
            self._cache[site_id] = (mtime, data)
            return data

    def members(self, site_id: str, name: str) -> list[str]:
        members = self.groups(site_id).get(name)
        if not members:
            raise TargetGroupError(f"목적지 묶음 {name!r} 이(가) 없거나 비어 있다")
        return list(members)

    def set_groups(self, site_id: str, groups: dict, location_store) -> dict[str, list[str]]:
        if not isinstance(groups, dict):
            raise TargetGroupError("groups 는 {이름: [location, ...]} 객체여야 한다")
        clean: dict[str, list[str]] = {}
        for name, members in groups.items():
            if not isinstance(name, str) or not name.strip() or ":" in name:
                raise TargetGroupError(f"묶음 이름이 올바르지 않다: {name!r}")
            if not isinstance(members, list) or not members or not all(isinstance(m, str) for m in members):
                raise TargetGroupError(f"묶음 {name!r} 의 구성은 location 이름 목록이어야 한다")
            maps = set()
            for member in members:
                try:
                    maps.add(location_store.get(member).map_id)
                except Exception:
                    raise TargetGroupError(f"묶음 {name!r}: location {member!r} 이(가) 없다") from None
            if len(maps) > 1:
                raise TargetGroupError(f"묶음 {name!r}: 한 맵의 location 만 묶을 수 있다")
            clean[name.strip()] = list(dict.fromkeys(members))
        path = self._path(site_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"groups": clean}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        with self._lock:
            self._cache.pop(site_id, None)
        return clean
