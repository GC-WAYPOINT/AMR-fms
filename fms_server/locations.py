"""
이름 붙은 좌표 (named location)
===============================

관리자가 `(x, y, theta)` 에 이름을 붙여 저장한다. job 은 나중에 raw 좌표 대신
이 이름으로 목적지를 지정하고, allocator 가 여기서 `Pose` 로 풀어 Order 에 싣는다.

**site 스코프.** 이름은 site 전체에서 유일하다. 좌표는 맵 프레임이므로 location
마다 `map_id` 를 함께 들고 있다 (한 site 에 맵이 여럿이면 프레임이 다르다).

    {data_root}/sites/{site_id}/locations.json
      { "locations": { "<name>": {map_id, x, y, theta, type, zone_id?, created_at, updated_at} } }

픽업스테이션 node 는 `type: pickup`(트레이 적재) 또는 `type: tray_return`(빈 트레이 반납)과
`zone_id`(같은 맵 pickup zone 의 ID)를 가진다. zone 하나에 종류별 node 하나이며
생성·자세 변경·삭제는 픽업스테이션 API(`fms_server/pickup_stations.py`)만 한다.

벤더 맵의 `annotations.json` location 과는 별개다. 그쪽은 버전별 콘텐츠 해시라
불변 — 여기는 관리자가 자유롭게 추가/수정하는 mutable 파일.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from common.map_annotations import LocationType, normalize_theta
from common.schemas import Pose
from fms_server.mapkit.store import MapStore, MapStoreError

log = logging.getLogger("fms.locations")

LOCATIONS_FILE = "locations.json"
# 픽업스테이션에 딸린 node 종류. zone_id 가 있어야 하고 일반 location API 로 만들 수 없다.
STATION_NODE_TYPES = (LocationType.PICKUP.value, LocationType.TRAY_RETURN.value)
_LOCATIONS_LOCK = threading.RLock()


class LocationError(Exception):
    """요청이 잘못됨 (HTTP 422 급)."""


class LocationNotFound(LocationError):
    """해당 이름의 location 이 없음 (HTTP 404 급)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_name(name: str) -> None:
    if not name or "/" in name or "\\" in name or name in (".", "..") or name.startswith("."):
        raise LocationError(f"허용되지 않는 location 이름: {name!r}")
    if len(name) > 128:
        raise LocationError("location 이름이 너무 길다 (128자 이하)")


@dataclass
class NamedLocation:
    name: str
    map_id: str          # 이 좌표가 속한 맵 프레임 (관리자 라벨)
    x: float
    y: float
    theta: float = 0.0
    type: str = LocationType.WAYPOINT.value
    created_at: str = ""
    updated_at: str = ""
    zone_id: Optional[str] = None  # type == pickup/tray_return 일 때만. 연결된 pickup zone (불변 스테이션 ID)
    groups: list = field(default_factory=list)  # 충전소·대기 위치를 쓸 수 있는 로봇 그룹 (비면 누구나)
    # FR-S-24: 이 location 이 사용 중이면 통로 대신 기다릴 location 이름, 이곳으로 동시에 향하는 작업 수 상한 (없으면 현장 기본)
    wait_point: Optional[str] = None
    max_inbound: Optional[int] = None

    # 이전 로컬 확인 API의 읽기 호환 이름. 저장은 main의 필드 하나만 사용한다.
    @property
    def waiting_location(self):
        return self.wait_point

    @property
    def max_approaching(self):
        return self.max_inbound or 2

    @property
    def pose(self) -> Pose:
        return Pose(x=self.x, y=self.y, theta=self.theta)

    def to_dict(self) -> dict:
        # name 은 파일에서 key 로 쓰므로 값에는 넣지 않는다.
        data = {
            "map_id": self.map_id,
            "x": self.x,
            "y": self.y,
            "theta": self.theta,
            "type": self.type,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.zone_id is not None:
            data["zone_id"] = self.zone_id
        if self.groups:
            data["groups"] = list(self.groups)
        if self.wait_point:
            data["wait_point"] = self.wait_point
        if self.max_inbound:
            data["max_inbound"] = self.max_inbound
        return data

    @classmethod
    def from_dict(cls, name: str, data: dict) -> "NamedLocation":
        return cls(
            name=name,
            map_id=data["map_id"],
            x=float(data["x"]),
            y=float(data["y"]),
            theta=float(data.get("theta", 0.0)),
            type=data.get("type", LocationType.WAYPOINT.value),
            created_at=data.get("created_at", ""),
            updated_at=data.get("updated_at", ""),
            zone_id=data.get("zone_id"),
            groups=list(data.get("groups") or []),
            wait_point=data.get("wait_point", data.get("waiting_location")) or None,
            max_inbound=(int(data["max_inbound"]) if data.get("max_inbound") else
                         int(data.get("max_approaching", 2)) if 'max_inbound' not in data and data.get('waiting_location') else None),
        )


class LocationStore:
    """
    site 하나의 named location 을 `locations.json` 에 보관한다. 스레드 안전.
    파일은 작아서 매 연산마다 통째로 읽고 쓴다 (site.json 과 동일한 방식).
    """

    def __init__(self, site_dir: Path, map_store: MapStore) -> None:
        self._path = Path(site_dir) / LOCATIONS_FILE
        self._maps = map_store
        # 요청마다 LocationStore가 생성된다. 같은 파일의 읽기/쓰기를 인스턴스 간에도 보호한다.
        self._lock = _LOCATIONS_LOCK

    # -- 영속화 --------------------------------------------------------

    def _load(self) -> dict[str, NamedLocation]:
        if not self._path.is_file():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            log.error("locations.json 로드 실패 %s: %s", self._path, exc)
            return {}
        out: dict[str, NamedLocation] = {}
        for name, entry in (raw.get("locations") or {}).items():
            try:
                out[name] = NamedLocation.from_dict(name, entry)
            except (KeyError, ValueError) as exc:
                log.error("location %r 엔트리 무시: %s", name, exc)
        return out

    def _save(self, locs: dict[str, NamedLocation]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"locations": {n: loc.to_dict() for n, loc in sorted(locs.items())}}
        temporary = self._path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        temporary.replace(self._path)

    # -- 검증 --------------------------------------------------------

    def _require_map(self, map_id: str) -> None:
        try:
            self._maps.get_map(map_id)
        except MapStoreError:
            raise LocationError(f"맵 {map_id!r} 가 이 site 에 없다 — 먼저 업로드해라") from None

    def _pose_warnings(self, map_id: str, x: float, y: float) -> list[str]:
        """좌표가 맵 안이고 주행 가능 셀인지. 치명적이지 않으니 경고로만."""
        try:
            model = self._maps.load_map_model(map_id)
        except MapStoreError:
            return ["맵에 활성 버전이 없어 좌표 검증을 생략했다"]
        warnings: list[str] = []
        if not model.in_bounds(x, y):
            x0, x1, y0, y1 = model.world_extent
            warnings.append(
                f"({x:.3f}, {y:.3f}) 가 맵 범위 밖 [{x0:.2f}, {x1:.2f}] x [{y0:.2f}, {y1:.2f}]"
            )
        elif not model.is_free(x, y):
            warnings.append(f"({x:.3f}, {y:.3f}) 셀이 {model.cell_at(x, y).value} — 주행 불가 지점")
        return warnings

    @staticmethod
    def _coerce_type(raw: str) -> str:
        return LocationType(raw).value  # 모르는 값은 _missing_ 으로 OTHER

    # -- 조회 --------------------------------------------------------

    def list(self) -> list[NamedLocation]:
        with self._lock:
            return sorted(self._load().values(), key=lambda loc: loc.name)

    def get(self, name: str) -> NamedLocation:
        with self._lock:
            loc = self._load().get(name)
        if loc is None:
            raise LocationNotFound(f"location {name!r} 없음")
        return loc

    def by_zone(self, zone_id: str) -> list[NamedLocation]:
        """pickup zone 에 연결된 node 목록. 정상이면 픽업·반납 각 1개다 (이상 상태 확인용으로 목록 반환)."""
        with self._lock:
            return [loc for loc in self._load().values() if loc.zone_id == zone_id]

    def resolve_pose(self, name: str) -> tuple[str, Pose]:
        """이름 -> (map_id, Pose). allocator 가 목적지 지정에 쓴다."""
        loc = self.get(name)
        return loc.map_id, loc.pose

    # -- 쓰기 --------------------------------------------------------

    def create(
        self,
        name: str,
        map_id: str,
        x: float,
        y: float,
        theta: float = 0.0,
        type: str = LocationType.WAYPOINT.value,
        *,
        zone_id: Optional[str] = None,
    ) -> tuple[NamedLocation, list[str]]:
        _check_name(name)
        theta = normalize_theta(theta)
        loc_type = self._coerce_type(type)
        if (loc_type in STATION_NODE_TYPES) != (zone_id is not None):
            raise LocationError("픽업·반납 지점은 픽업스테이션으로만 등록할 수 있다 (zone 과 함께)")
        with self._lock:
            locs = self._load()
            if name in locs:
                raise LocationError(f"location {name!r} 가 이미 있다")
            if zone_id is not None and any(loc.zone_id == zone_id and loc.type == loc_type
                                           for loc in locs.values()):
                raise LocationError("이 픽업 구역에는 같은 종류의 지점이 이미 연결되어 있다")
            self._require_map(map_id)
            pose = Pose(x=x, y=y, theta=theta)  # theta 범위 검증
            now = _now_iso()
            loc = NamedLocation(
                name=name, map_id=map_id, x=pose.x, y=pose.y, theta=pose.theta,
                type=loc_type, created_at=now, updated_at=now, zone_id=zone_id,
            )
            locs[name] = loc
            self._save(locs)
        log.info("location 등록: %s -> 맵 %s (%.3f, %.3f, %.3f)", name, map_id, loc.x, loc.y, loc.theta)
        return loc, self._pose_warnings(loc.map_id, loc.x, loc.y)

    def update(
        self,
        name: str,
        *,
        new_name: Optional[str] = None,
        map_id: Optional[str] = None,
        x: Optional[float] = None,
        y: Optional[float] = None,
        theta: Optional[float] = None,
        type: Optional[str] = None,
        groups: Optional[list] = None,
        wait_point: Optional[str] = None,
        max_inbound: Optional[int] = None,
    ) -> tuple[NamedLocation, list[str]]:
        """wait_point 는 "" 이면 지우고, max_inbound 는 0 이면 지운다 (FR-S-24). None 은 그대로 둔다."""
        if max_inbound is not None and (isinstance(max_inbound, bool) or not 0 <= int(max_inbound) <= 50):
            raise LocationError("동시 접근 상한은 0(현장 기본)~50 이어야 한다")
        if groups is not None:
            if any(not isinstance(g, str) or not g.strip() or len(g) > 64 for g in groups):
                raise LocationError("그룹 이름은 1~64자 문자열이어야 한다")
            groups = list(dict.fromkeys(g.strip() for g in groups))
        with self._lock:
            locs = self._load()
            loc = locs.get(name)
            if loc is None:
                raise LocationNotFound(f"location {name!r} 없음")
            target_name = new_name.strip() if new_name is not None else name
            _check_name(target_name)
            if target_name != name and target_name in locs:
                raise LocationError(f"location {target_name!r} 가 이미 있다")
            new_map = map_id if map_id is not None else loc.map_id
            new_x = x if x is not None else loc.x
            new_y = y if y is not None else loc.y
            new_theta = normalize_theta(theta) if theta is not None else loc.theta
            new_type = self._coerce_type(type) if type is not None else loc.type
            if new_type != loc.type and (new_type in STATION_NODE_TYPES or loc.type in STATION_NODE_TYPES):
                raise LocationError("픽업·반납 지점 종류는 바꿀 수 없다. 픽업스테이션을 추가·삭제하세요.")
            if map_id is not None:
                self._require_map(new_map)
            new_wait = loc.wait_point if wait_point is None else (wait_point.strip() or None)
            if new_wait is not None:
                other = locs.get(new_wait)
                if other is None or new_wait in (name, target_name):
                    raise LocationError(f"대기 지점 {new_wait!r} 은 이 현장의 다른 location 이어야 한다")
                if other.map_id != new_map:
                    raise LocationError(f"대기 지점 {new_wait!r} 은 같은 맵({new_map})에 있어야 한다")
            new_cap = loc.max_inbound if max_inbound is None else (int(max_inbound) or None)
            pose = Pose(x=new_x, y=new_y, theta=new_theta)
            loc = NamedLocation(
                name=target_name, map_id=new_map, x=pose.x, y=pose.y, theta=pose.theta,
                type=new_type, created_at=loc.created_at, updated_at=_now_iso(),
                zone_id=loc.zone_id, groups=groups if groups is not None else list(loc.groups),
                wait_point=new_wait, max_inbound=new_cap,
            )
            del locs[name]
            locs[target_name] = loc
            if target_name != name:
                for other in locs.values():   # 이 location 을 대기 지점으로 쓰던 곳도 새 이름으로
                    if other.wait_point == name:
                        other.wait_point = target_name
            for other in locs.values():
                if other.wait_point and locs[other.wait_point].map_id != other.map_id:
                    raise LocationError('참조 중인 대기 지점을 다른 맵으로 옮길 수 없습니다.')
            self._save(locs)
        log.info("location 수정: %s -> 맵 %s (%.3f, %.3f, %.3f)", name, loc.map_id, loc.x, loc.y, loc.theta)
        return loc, self._pose_warnings(loc.map_id, loc.x, loc.y)

    def delete(self, name: str, *, allow_pickup: bool = False) -> None:
        with self._lock:
            locs = self._load()
            if name not in locs:
                raise LocationNotFound(f"location {name!r} 없음")
            if locs[name].type in STATION_NODE_TYPES and not allow_pickup:
                raise LocationError("픽업·반납 지점은 픽업스테이션 삭제로만 지울 수 있다")
            users = sorted(n for n, other in locs.items() if other.wait_point == name)
            if users:
                raise LocationError(f"{', '.join(users)} 의 대기 지점이다 — 그 location 의 대기 지점을 먼저 바꾸세요")
            del locs[name]
            self._save(locs)
        log.info("location 삭제: %s", name)

    def configure_approach(self, name, waiting_location, max_approaching=2):
        """구 로컬 API를 main의 단일 대기점·상한 설정에 연결한다."""
        if isinstance(max_approaching, bool) or not isinstance(max_approaching, int) or not 1 <= max_approaching <= 50:
            raise LocationError('접근 상한은 1~50의 정수입니다.')
        with self._lock:
            loc = self.get(name)
            if waiting_location is not None:
                waiting = self.get(waiting_location)
                if waiting_location == name or waiting.map_id != loc.map_id or waiting.type != 'parking':
                    raise LocationError('대기 지점은 같은 맵의 다른 대기/주차 위치여야 합니다.')
            updated, _ = self.update(name, wait_point=waiting_location or '',
                                     max_inbound=max_approaching if waiting_location else 0)
            return updated
