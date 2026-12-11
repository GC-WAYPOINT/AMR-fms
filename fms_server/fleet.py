"""
로봇 상태 레지스트리
===================

`mqtt_client` 가 수신한 최신 `State` / `Connection` 을 robot_id 별로 보관한다.
**FMS 가 아는 로봇 상태는 이게 전부** — 로봇을 직접 시뮬레이션하지 않는다
(CLAUDE.md 3번 원칙).

스레드 안전성
-------------
paho-mqtt 콜백은 자체 네트워크 스레드에서 돈다. FastAPI 핸들러는 asyncio
이벤트 루프에서 돈다. 둘이 같은 `Fleet` 을 만지므로 모든 접근을 `RLock` 으로
감싼다. 스냅샷은 항상 복사본을 돌려준다 (호출자가 lock 밖에서 자유롭게 읽도록).

변경 알림
---------
`add_listener(cb)` 로 등록하면 state/connection 이 바뀔 때마다 `FleetEvent` 로
콜백된다. 콜백은 **paho 스레드에서 호출될 수 있으므로** 그 안에서 블로킹하거나
asyncio 객체를 직접 만지면 안 된다 — 이벤트를 큐에 넣고 빠져나와야 한다
(`api/robots.py` 의 WebSocket 브로드캐스터가 그 방식).
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from common.schemas import ConnectionState, Factsheet, State

REORDER_WINDOW_S = 2.0      # 이 시간 안에 온 더 작은 header_id 는 늦게 도착한 옛 state 로 본다
STALE_CONNECTION_S = 1.0    # 마지막 state 보다 이만큼 이전 timestamp 의 OFFLINE 은 옛 메시지
ID_CONFLICT_WINDOW_S = 20.0   # 이 창 안에서
ID_CONFLICT_CONNECTIONS = 6   # connection 메시지가 이만큼 오거나 (정상 재접속은 2건: 끊김 + ONLINE)
ID_CONFLICT_JUMP_M = 3.0      # 1초 안에 이보다 먼 위치 점프가 3번이면 같은 ID 두 로봇으로 본다
ID_CONFLICT_HOLD_S = 60.0     # 마지막 신호 뒤 이 시간 동안 충돌로 표시·배정 제외


class RobotLiveness(str, Enum):
    """레지스트리가 보는 로봇의 생존 상태. `RobotState` 와는 다른 축이다."""

    ONLINE = "ONLINE"          # connection ONLINE + 최근에 state 를 받음
    STALE = "STALE"            # connection 은 ONLINE 인데 state 가 끊긴 지 오래
    OFFLINE = "OFFLINE"        # 정상 종료 (Connection.OFFLINE)
    LOST = "LOST"              # LWT 로 브로커가 CONNECTION_BROKEN 발행
    UNKNOWN = "UNKNOWN"        # state 만 받았고 connection 소식이 없음
    UNREGISTERED = "UNREGISTERED"  # 접속은 했지만 어느 site 에도 등록 안 됨.
                                   # Fleet 자체는 이 값을 만들지 않는다 — site 정보를
                                   # 아는 뷰/코디네이터 계층이 덧씌운다 (resolve_liveness)


@dataclass
class RobotRecord:
    """로봇 하나에 대해 FMS 가 아는 전부."""

    robot_id: str
    state: Optional[State] = None
    connection: Optional[ConnectionState] = None
    factsheet: Optional[Factsheet] = None    # 로봇 사양 (보고하는 클라이언트만)

    first_seen: float = field(default_factory=time.time)
    last_state_at: Optional[float] = None        # 벽시계 (API·화면 표시용)
    last_connection_at: Optional[float] = None
    # 경과 시간 판정용 단조 시계. 벽시계는 NTP 보정·수동 변경으로 뒤로 갈 수 있다 (QA D-13).
    last_state_mono: Optional[float] = None
    last_connection_mono: Optional[float] = None
    header_reset: bool = False   # connection ONLINE 뒤 첫 state 는 header_id 가 작아도 받는다
    # 같은 robot_id 로 두 프로세스가 붙으면 브로커가 서로를 끊어 connection 이 반복되고 위치가 튄다 (QA D-12)
    id_conflict_at: Optional[float] = None       # 마지막으로 의심 신호를 본 단조 시각
    _conn_times: list = field(default_factory=list, repr=False)
    _jump_times: list = field(default_factory=list, repr=False)
    _prev_pose: Optional[tuple] = field(default=None, repr=False)   # 직전 state 의 앞 state 위치

    def id_conflict(self, now: Optional[float] = None) -> bool:
        """최근 ID_CONFLICT_HOLD_S 안에 ID 충돌 신호가 있었나."""
        if self.id_conflict_at is None:
            return False
        return (time.monotonic() if now is None else now) - self.id_conflict_at <= ID_CONFLICT_HOLD_S

    def liveness(self, stale_after: float, now: Optional[float] = None) -> RobotLiveness:
        """now 를 주면(시험용, 벽시계) last_state_at 기준, 아니면 단조 시계로 경과 시간을 잰다."""
        if self.last_state_at is None:
            age = None
        elif now is not None or self.last_state_mono is None:
            age = (time.time() if now is None else now) - self.last_state_at
        else:
            age = time.monotonic() - self.last_state_mono
        fresh = age is not None and age <= stale_after

        if self.connection in (ConnectionState.CONNECTION_BROKEN, ConnectionState.OFFLINE):
            # 끊김 소식 뒤에 state 가 또 왔으면 로봇은 살아 있다 (늦게 도착한 옛 connection, QA D-03)
            revived = (fresh and self.last_state_mono is not None and self.last_connection_mono is not None
                       and self.last_state_mono > self.last_connection_mono)
            if not revived:
                return (RobotLiveness.LOST if self.connection == ConnectionState.CONNECTION_BROKEN
                        else RobotLiveness.OFFLINE)
            return RobotLiveness.ONLINE

        if self.last_state_at is None:
            # connection ONLINE 은 봤지만 아직 state 가 없다.
            return RobotLiveness.UNKNOWN if self.connection is None else RobotLiveness.STALE
        if self.connection == ConnectionState.ONLINE:
            return RobotLiveness.ONLINE if fresh else RobotLiveness.STALE
        # connection 소식이 아예 없는데 state 는 들어오는 경우 (retain 유실 등).
        return RobotLiveness.ONLINE if fresh else RobotLiveness.UNKNOWN

    @property
    def traffic_control(self) -> bool:
        """점유 존 제어 지원. Factsheet 가 있으면 그 값, 없으면(구형) State 값."""
        if self.factsheet is not None:
            return self.factsheet.traffic_control
        return bool(self.state and self.state.traffic_control)

    def supports(self, action_types) -> bool:
        """이 액션들을 수행할 수 있나. Factsheet 가 없으면 알 수 없으므로 된다고 본다."""
        if self.factsheet is None or not self.factsheet.actions:
            return True
        return set(action_types) <= set(self.factsheet.actions)

    def available_for_job(self, stale_after: float, now: Optional[float] = None) -> bool:
        """새 작업을 받을 수 있나. 할당기(allocator)가 보는 술어.

        맵 버전 게이팅은 여기서 하지 않는다 — 활성 맵을 아는 건 allocator 다.
        """
        if self.state is None:
            return False
        if self.liveness(stale_after, now) != RobotLiveness.ONLINE:
            return False
        if self.id_conflict():
            return False   # 어느 프로세스가 오더를 받을지 모른다
        return self.state.is_available


@dataclass
class FleetEvent:
    kind: str            # "state" | "connection" | "removed"
    robot_id: str
    record: RobotRecord  # 이벤트 시점의 스냅샷 (복사본)


ListenerCallback = Callable[[FleetEvent], None]


class Fleet:
    """robot_id -> RobotRecord 레지스트리. 스레드 안전."""

    def __init__(self, stale_after: float = 3.0) -> None:
        self._lock = threading.RLock()
        self._robots: dict[str, RobotRecord] = {}
        self._listeners: list[ListenerCallback] = []
        self.stale_after = stale_after
        self.dropped_states = 0          # header_id 역순으로 버린 state 수 (관측용)
        self.dropped_connections = 0     # 오래된 timestamp 로 버린 OFFLINE 수

    # -- 갱신 (mqtt_client 가 호출) ---------------------------------------

    def apply_state(self, state: State) -> bool:
        """state 를 반영한다. header_id 가 마지막보다 작은(늦게 도착한 옛) state 는 버리고 False.

        로봇이 재시작하면 header_id 가 처음부터 다시 시작하므로, connection ONLINE 을 받으면 기준을 지우고
        (`apply_connection`), 마지막으로 받아들인 state 가 REORDER_WINDOW_S 보다 오래됐으면 작은 값도 받는다
        (ONLINE 을 놓친 재시작에 영영 갇히지 않게). VDA 5050 headerId, QA D-14."""
        now, mono = time.time(), time.monotonic()
        with self._lock:
            record = self._robots.setdefault(state.robot_id, RobotRecord(robot_id=state.robot_id))
            prev = record.state
            if (prev is not None and state.header_id < prev.header_id and not record.header_reset
                    and record.last_state_mono is not None and mono - record.last_state_mono <= REORDER_WINDOW_S):
                self.dropped_states += 1
                return False
            # 두 프로세스의 보고가 섞이면 위치가 A -> B -> A 로 오간다. 한 방향 순간이동(재배치)은 세지 않는다.
            before = record._prev_pose
            if (prev is not None and before is not None and record.last_state_mono is not None
                    and mono - record.last_state_mono < 1.0 and prev.map_id == state.map_id
                    and math.hypot(state.pose.x - prev.pose.x, state.pose.y - prev.pose.y) > ID_CONFLICT_JUMP_M
                    and math.hypot(state.pose.x - before[0], state.pose.y - before[1]) < 1.0):
                record._jump_times = [t for t in record._jump_times if mono - t <= ID_CONFLICT_WINDOW_S] + [mono]
                if len(record._jump_times) >= 3:
                    record.id_conflict_at = mono
            record._prev_pose = (prev.pose.x, prev.pose.y) if prev is not None else None
            record.state = state
            record.header_reset = False
            record.last_state_at = now
            record.last_state_mono = mono
            snapshot = _copy_record(record)
        self._emit(FleetEvent(kind="state", robot_id=state.robot_id, record=snapshot))
        return True

    def apply_connection(self, robot_id: str, connection: ConnectionState,
                         timestamp: Optional[float] = None) -> bool:
        """connection 을 반영한다. 마지막 state 보다 오래된 timestamp 의 OFFLINE 은 버리고 False.

        정상 종료 OFFLINE 은 로봇이 종료 순간에 발행하므로 마지막 state 보다 새롭다. 그보다 오래된 OFFLINE 은 늦게
        도착한 옛 메시지다 (QA D-03). LWT(CONNECTION_BROKEN)는 접속 시각이 찍혀 있어 timestamp 로 거르지 않는다."""
        now, mono = time.time(), time.monotonic()
        with self._lock:
            record = self._robots.setdefault(robot_id, RobotRecord(robot_id=robot_id))
            last = record.state.timestamp if record.state is not None else None
            if (connection == ConnectionState.OFFLINE and timestamp is not None and last is not None
                    and timestamp < last - STALE_CONNECTION_S):
                self.dropped_connections += 1
                return False
            if connection == ConnectionState.ONLINE:
                record.header_reset = True   # 재시작한 로봇은 header_id 를 처음부터 센다
            if connection != record.connection:   # 같은 값 반복(retain 재수신 등)은 세지 않는다
                record._conn_times = [t for t in record._conn_times if mono - t <= ID_CONFLICT_WINDOW_S] + [mono]
                if len(record._conn_times) >= ID_CONFLICT_CONNECTIONS:
                    record.id_conflict_at = mono
            record.connection = connection
            record.last_connection_at = now
            record.last_connection_mono = mono
            snapshot = _copy_record(record)
        self._emit(FleetEvent(kind="connection", robot_id=robot_id, record=snapshot))
        return True

    def apply_factsheet(self, factsheet: Factsheet) -> None:
        with self._lock:
            record = self._robots.setdefault(factsheet.robot_id, RobotRecord(robot_id=factsheet.robot_id))
            record.factsheet = factsheet
            snapshot = _copy_record(record)
        self._emit(FleetEvent(kind="factsheet", robot_id=factsheet.robot_id, record=snapshot))

    def forget(self, robot_id: str) -> bool:
        """레지스트리에서 로봇을 지운다 (테스트/운영 정리용)."""
        with self._lock:
            record = self._robots.pop(robot_id, None)
            if record is None:
                return False
            snapshot = _copy_record(record)
        self._emit(FleetEvent(kind="removed", robot_id=robot_id, record=snapshot))
        return True

    # -- 조회 (API 가 호출) ---------------------------------------------

    def get(self, robot_id: str) -> Optional[RobotRecord]:
        with self._lock:
            record = self._robots.get(robot_id)
            return _copy_record(record) if record is not None else None

    def all(self) -> list[RobotRecord]:
        with self._lock:
            return [_copy_record(r) for r in self._robots.values()]

    def available_robots(self, now: Optional[float] = None) -> list[RobotRecord]:
        with self._lock:
            return [
                _copy_record(r)
                for r in self._robots.values()
                if r.available_for_job(self.stale_after, now)
            ]

    # -- 리스너 -------------------------------------------------------------

    def add_listener(self, callback: ListenerCallback) -> Callable[[], None]:
        """변경 리스너 등록. 해제 함수를 돌려준다."""
        with self._lock:
            self._listeners.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._listeners:
                    self._listeners.remove(callback)

        return unsubscribe

    def _emit(self, event: FleetEvent) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(event)
            except Exception:  # 리스너 하나가 죽어도 레지스트리는 계속 돈다
                import logging

                logging.getLogger("fms.fleet").exception("fleet listener 콜백 실패")


def _copy_record(record: RobotRecord) -> RobotRecord:
    """RobotRecord 얕은 복사. State/ConnectionState 는 불변이라 공유해도 안전."""
    return RobotRecord(
        robot_id=record.robot_id,
        state=record.state,
        connection=record.connection,
        factsheet=record.factsheet,
        first_seen=record.first_seen,
        last_state_at=record.last_state_at,
        last_connection_at=record.last_connection_at,
        last_state_mono=record.last_state_mono,
        last_connection_mono=record.last_connection_mono,
        id_conflict_at=record.id_conflict_at,
    )
