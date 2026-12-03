"""
FMS <-> Robot Client 통신 메시지 스키마
=======================================

이 파일은 FMS 서버와 로봇 클라이언트가 공유하는 '계약서'다.
양쪽 모두 이 파일을 import 해서 사용한다.

    common/
      schemas.py   <- 이 파일
    fms_server/
    robot_client/

VDA5050 규격을 참고하여 단순화했다.

MQTT 토픽
---------
    fms/v1/{robot_id}/connection   Robot -> FMS   접속 상태 (LWT 사용, retain)
    fms/v1/{robot_id}/state        Robot -> FMS   주기 상태 보고 (200ms)
    fms/v1/{robot_id}/order        FMS -> Robot   작업 지시서
    fms/v1/{robot_id}/instant      FMS -> Robot   즉시 명령 (긴급정지 등)

Pydantic v2 기준.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

PROTOCOL_VERSION = "1.0"


# =============================================================================
# 공통 베이스
# =============================================================================

class FmsMessage(BaseModel):
    """모든 메시지의 공통 헤더."""

    model_config = ConfigDict(
        extra="forbid",        # 정의되지 않은 필드가 오면 에러 -> 오타 조기 발견
        use_enum_values=False,
        validate_assignment=True,
    )

    version: str = PROTOCOL_VERSION
    header_id: int = Field(ge=0, description="송신자별 단조 증가 카운터. 유실/순서 검출용")
    timestamp: float = Field(description="시뮬레이션 시각(초). 실시간 모드면 unix time")
    robot_id: str = Field(min_length=1, description="예: AMR-001")


# =============================================================================
# Enum 정의
# =============================================================================

class RobotState(str, Enum):
    """
    로봇 상태머신. 실물 로봇 인터페이스(start/stop/emergency 버튼, auto/manual
    토글)를 기준으로 정의했다. 다섯 값은 서로 배타적이다.

        IDLE       대기. job 수신 가능
        BUSY       job 수행 중. 세부 단계는 State.sub_state 참조
        CHARGING   충전 중
        ERROR      오류. 사람 개입 필요 (start 버튼 / RESET_ERROR 로 해제)
        EMERGENCY  e-stop 래치가 걸림 (제어판 버튼 또는 EMERGENCY_STOP). 래치를 다시 누르거나 RELEASE_ESTOP 으로만 풀린다

    EMERGENCY 는 다른 상태를 **덮어써서 보고하는 값**이다. 로봇 내부에서는
    base state(IDLE/BUSY/CHARGING/ERROR)를 그대로 들고 있다가 래치가 풀리면
    즉시 그 상태로 돌아간다 — 진행 중이던 job 도 유지된다 (PAUSE 와 동일한 동작).
    그래서 EMERGENCY 는 errors[] 에 FATAL 로 들어가지 않는다. FATAL 로 넣으면
    "FATAL 이면 오더를 버린다" 규칙을 타서 job 이 사라진다.

    OFFLINE 은 여기 없다. 전원이 꺼진 로봇은 자기가 OFFLINE 이라고 발행할 수
    없기 때문이다 — connection 토픽의 ConnectionState 로 브로커가 대신 알린다.
    """

    IDLE = "IDLE"
    BUSY = "BUSY"
    CHARGING = "CHARGING"
    ERROR = "ERROR"
    EMERGENCY = "EMERGENCY"


class BusySubState(str, Enum):
    """
    BUSY 의 세부 단계. state == BUSY 일 때만 값이 있다.

    WAITING 을 BUSY 안에 묻지 않고 따로 남긴 이유: 트래픽 제어의 데드락 감지는
    "A 가 B 를 기다리고 B 가 A 를 기다린다" 를 봐야 하는데, BUSY 만 봐서는
    주행 중인지 통행권 대기인지 구분할 수 없다.

    실제로 움직이고 있는지 여부와는 별개다. paused / mode==MANUAL 로 정지해
    있어도 sub_state 는 그 job 이 어느 단계에 있는지를 계속 가리킨다.
    """

    MOVING = "MOVING"            # 노드 간 이동
    WAITING = "WAITING"          # released=false 노드 앞에서 통행권 대기
    ACTING = "ACTING"            # PICK/DROP 수행 중 (CHARGE 는 CHARGING 상태로 빠진다)


class OperatingMode(str, Enum):
    """
    로봇 패널의 auto/manual 토글 스위치.

    MANUAL 이면 신규 job 을 받지 않고, 진행 중이던 job 은 일시정지한다
    (사람이 조이스틱으로 몰고 가는 상황). AUTO 로 되돌리면 현재 위치 기준으로
    경로를 다시 짜서 이어서 수행한다.
    """

    AUTO = "AUTO"
    MANUAL = "MANUAL"


class PauseSource(str, Enum):
    """
    일시정지를 건 주체. 사람이 손으로 세운 로봇을 원격에서 푸는 걸 막는다.

        LOCAL  로봇 패널 start 버튼 / 로컬 제어판. FMS 는 이걸 풀 수 없다
        FMS    FMS 의 PAUSE 즉시명령. FMS/로컬 양쪽 다 풀 수 있다
    """

    LOCAL = "LOCAL"
    FMS = "FMS"


class ActionType(str, Enum):
    """노드에서 수행할 동작."""

    PICK = "PICK"
    DROP = "DROP"
    CHARGE = "CHARGE"
    WAIT = "WAIT"
    STRAIGHT = "STRAIGHT"   # 경로계획 없이 노드 theta 방향 직선 이동. params: distance(+전진/-후진), speed
    DOCK = "DOCK"           # 충전기 도킹 후 충전하며 대기. params: entry, undock_distance, min_charge, speed
    PARK = "PARK"           # 정밀 주차 후 대기. params: entry, undock_distance, speed


class ActionStatus(str, Enum):
    WAITING = "WAITING"
    RUNNING = "RUNNING"
    FINISHED = "FINISHED"
    FAILED = "FAILED"


class ErrorLevel(str, Enum):
    WARNING = "WARNING"   # 작업 계속 가능
    FATAL = "FATAL"       # 작업 중단, 재배정 필요


class ConnectionState(str, Enum):
    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"              # 정상 종료
    CONNECTION_BROKEN = "CONNECTION_BROKEN"  # LWT 로 브로커가 대신 발행


class LocalizationState(str, Enum):
    """
    로봇이 자기 위치를 아는가. state 와 별개 축이다 (paused 처럼).

    켜자마자, 그리고 다른 맵(층)으로 바뀐 직후는 UNLOCALIZED 다. 위치 힌트(INIT_POSITION /
    로봇 제어판)를 받으면 LOCALIZING 동안 라이다 스캔 매칭을 하고 LOCALIZED 또는 (실패하면)
    UNLOCALIZED 로 돌아간다. LOCALIZED 가 아니면 주행하지 않고 오더도 받지 않는다.
    """

    UNLOCALIZED = "UNLOCALIZED"
    LOCALIZING = "LOCALIZING"
    LOCALIZED = "LOCALIZED"


class InstantActionType(str, Enum):
    """
    FMS 가 보내는 즉시 명령.

    원격 정지는 두 가지다. PAUSE 는 일시정지(로컬 pause 는 FMS 가 못 푼다), EMERGENCY_STOP 은
    제어판 E-STOP 과 같은 래치(EMERGENCY 상태)로 RELEASE_ESTOP 으로만 풀린다. 둘 다 오더는 유지한다.
    """

    CANCEL_ORDER = "CANCEL_ORDER"
    PAUSE = "PAUSE"                  # 원격 일시정지 (pause_source=FMS). job 은 유지된다
    RESUME = "RESUME"                # FMS 가 건 pause 만 풀 수 있다 (LOCAL 은 못 푼다)
    RESET_ERROR = "RESET_ERROR"
    SET_MAP = "SET_MAP"             # "이 맵으로 갈아타라". params: map_id, map_version, url
                                    #   map_id = FMS 전역 고유 id (map_uid). 로봇은 이걸
                                    #   맵 이름으로 삼는다 (다수 로봇이 이름만 보고 동일 맵 판별).
                                    #   url 로 HTTP GET 해서 맵 번들을 받는다 (MQTT 로는 안 보낸다).
                                    #   로봇은 manifest sha 를 비교해 이미 최신이면 다운로드를 건너뛴다.
                                    #   동기화가 끝나면 State.map_id(=map_uid)/map_version 을 실어 보고한다.
    INJECT_FAULT = "INJECT_FAULT"    # 시뮬레이터 전용: 장애 주입. params.fault 가
                                    #   SPEED_DEGRADE(factor) · BATTERY_DRAIN(factor) · POSE_NOISE(sigma) · STALL(prob, stall_sec)
                                    #   이면 점진 이상 (+ ramp_sec, duration_sec). 상태·errors[] 를 바꾸지 않는다 (AI-3 라벨용).
                                    #   그 밖의 문자열은 그 이름의 FATAL 오류로 즉시 ERROR (오더 폐기)
    CLEAR_FAULT = "CLEAR_FAULT"      # 시뮬레이터 전용: 점진 이상 해제. params.fault (없으면 전부)
    EMERGENCY_STOP = "EMERGENCY_STOP"  # 원격 비상정지 래치 (EMERGENCY). params.reason (선택). 오더·예약 유지
    RELEASE_ESTOP = "RELEASE_ESTOP"  # 비상정지 해제. 로봇이 현재 위치에서 다시 계획해 남은 노드를 이어 간다
    INJECT_OBSTACLE = "INJECT_OBSTACLE"  # 개발용: 동적 장애물 수동 배치 (tools/place_obstacle.py)
    CLEAR_OBSTACLE = "CLEAR_OBSTACLE"    # 개발용: 수동 배치 장애물 제거 (obstacle_id 없으면 전체)
    START_OBSTACLE_ZONE = "START_OBSTACLE_ZONE"  # 개발용: 구역 통과형 장애물 스폰 시작/재설정 (tools/obstacle_zone.py)
    STOP_OBSTACLE_ZONE = "STOP_OBSTACLE_ZONE"    # 개발용: 신규 스폰 중단 (이미 나온 장애물은 유지)
    INIT_POSITION = "INIT_POSITION"  # 위치 힌트. params: x, y (필수), theta (기본 0), map_id (선택 —
                                    #   지금 맵 uid 와 다르면 로봇이 무시한다. SET_MAP 다운로드보다 먼저 도착한 힌트 방지).
                                    #   로봇은 그 근처에서 라이다 스캔 매칭으로 정밀 위치를 잡는다 (State.localization)


# =============================================================================
# 값 객체
# =============================================================================

class Pose(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: float
    y: float
    theta: float = Field(ge=-3.15, le=3.15, description="라디안, -pi ~ pi")


class Action(BaseModel):
    """노드에 도착한 뒤 수행할 동작."""

    model_config = ConfigDict(extra="forbid")

    action_id: str
    action_type: ActionType
    duration: float = Field(default=0.0, ge=0, description="예상 소요 시간(초)")
    payload_id: Optional[str] = Field(default=None, description="적재물 식별자")
    params: dict[str, float | str | bool] = Field(
        default_factory=dict,
        description=(
            "액션별 인자. STRAIGHT: distance(m, 0 아님, +전진/-후진), speed(m/s, 선택). "
            "DOCK/PARK: entry(FORWARD|BACKWARD), undock_distance(m > 0), speed(선택), "
            "DOCK 은 min_charge(% 0~100, 이 이상 충전돼야 다음 job 을 받는다) 추가. "
            "DOCK/PARK 의 노드 position 은 진입 완료 자세이고, 로봇은 그 앞 undock_distance "
            "지점까지 경로계획으로 간 뒤 직선으로 들어간다. 빠져나올 때도 같은 직선을 되짚는다."
        ),
    )

    @model_validator(mode="after")
    def _check_params(self) -> "Action":
        # C++ check_action_params (src/schemas.cpp) 와 같은 규칙
        def num(key: str) -> float:
            v = self.params.get(key)
            if isinstance(v, bool) or v is None:
                raise ValueError(f"{self.action_type.value} 는 숫자 params.{key} 가 필요하다")
            try:
                return float(v)
            except ValueError:
                raise ValueError(f"{self.action_type.value} 는 숫자 params.{key} 가 필요하다") from None

        t = self.action_type
        if t in (ActionType.STRAIGHT, ActionType.DOCK, ActionType.PARK):
            if "speed" in self.params and not num("speed") > 0:
                raise ValueError("params.speed 는 0 보다 커야 한다")
        if t == ActionType.STRAIGHT and num("distance") == 0:
            raise ValueError("STRAIGHT params.distance 는 0 이 아니어야 한다")
        if t in (ActionType.DOCK, ActionType.PARK):
            if self.params.get("entry") not in ("FORWARD", "BACKWARD"):
                raise ValueError(f"{t.value} params.entry 는 FORWARD|BACKWARD")
            if not num("undock_distance") > 0:
                raise ValueError(f"{t.value} params.undock_distance 는 0 보다 커야 한다")
            if t == ActionType.DOCK and not 0 <= num("min_charge") <= 100:
                raise ValueError("DOCK params.min_charge 는 0~100")
        return self


class TimeWindow(BaseModel):
    """트래픽 제어용 시공간 예약 구간."""

    model_config = ConfigDict(extra="forbid")

    enter: float = Field(description="진입 예정 시각(초)")
    exit: float = Field(description="이탈 예정 시각(초)")

    @model_validator(mode="after")
    def _check_order(self) -> "TimeWindow":
        if self.exit < self.enter:
            raise ValueError("exit 은 enter 보다 빠를 수 없다")
        return self


# =============================================================================
# Order : FMS -> Robot
# =============================================================================

class OrderNode(BaseModel):
    """오더를 구성하는 경유 노드 하나."""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    sequence_id: int = Field(ge=0, description="오더 내 순서. 0부터 증가")
    released: bool = Field(
        description=(
            "통행 허가 여부. false 면 로봇은 이 노드 직전에서 정지하고 "
            "WAITING 상태로 전환한다. 트래픽 제어의 실행 수단."
        )
    )
    position: Pose
    allowed_zone_ids: list[str] = Field(default_factory=list,
        description="이 노드로 가는 구간에서 통과를 허가한 점유 존 ID")
    action: Optional[Action] = None
    reserved_window: Optional[TimeWindow] = None


class Order(FmsMessage):
    """작업 지시서. 로봇은 이 노드 목록을 순서대로 처리한다."""

    order_id: str
    order_update_id: int = Field(
        default=0,
        ge=0,
        description=(
            "같은 order_id 로 노드를 추가하거나 released 를 갱신할 때 증가. "
            "로봇은 자신이 가진 값보다 큰 것만 수용한다."
        ),
    )
    task_id: Optional[str] = Field(default=None, description="상위 작업(WMS) 식별자")
    nodes: list[OrderNode] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_sequence(self) -> "Order":
        seqs = [n.sequence_id for n in self.nodes]
        if seqs != sorted(seqs):
            raise ValueError("nodes 는 sequence_id 오름차순이어야 한다")
        if len(set(seqs)) != len(seqs):
            raise ValueError("sequence_id 가 중복되었다")
        # released=false 이후에 다시 true 가 나오면 안 된다 (해제는 앞에서부터 연속)
        seen_false = False
        for n in self.nodes:
            if not n.released:
                seen_false = True
            elif seen_false:
                raise ValueError("released 는 앞에서부터 연속으로 true 여야 한다")
        return self


# =============================================================================
# State : Robot -> FMS
# =============================================================================

class Point(BaseModel):
    """방향 없는 좌표 하나. 계획된 경로의 경유점처럼 각도가 의미 없는 곳에 쓴다."""

    model_config = ConfigDict(extra="forbid")

    x: float
    y: float


class ObstacleInfo(BaseModel):
    """
    로봇이 센서로 감지한 동적 장애물 하나. 축 정렬 사각형(x, y 중심 + width, height)만
    표현한다 — 회전은 아직 없다. 로봇이 실제로 감지 범위 안에서 본 것만 보고한다
    (전역 장애물 목록이 아니다. robot_client/sim/dynamic_obstacles.py 참고).
    """

    model_config = ConfigDict(extra="forbid")

    x: float
    y: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class NodeProgress(BaseModel):
    """현재 오더에서 아직 남은 노드 정보."""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    sequence_id: int
    released: bool


class ActionProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str
    status: ActionStatus


class ErrorInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    error_type: str = Field(description="예: MOTOR_FAULT, BATTERY_CRITICAL")
    level: ErrorLevel
    description: str = ""


class BatteryInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    charge: float = Field(ge=0, le=100, description="잔량 %")
    charging: bool = False
    estimated_runtime: Optional[float] = Field(
        default=None, ge=0, description="현재 소모율 기준 잔여 가동 시간(초)"
    )


class LoadInfo(BaseModel):
    """로봇이 싣고 있는 적재물 하나. PICK 이 끝나면 생기고 DROP 이 끝나면 사라진다."""

    model_config = ConfigDict(extra="forbid")

    tray: str = Field(description="적재 칸. 로봇이 싣는 순서로 채운다 (예: T1, T2)")
    payload_id: str = Field(min_length=1)


class State(FmsMessage):
    """로봇 주기 상태 보고. FMS 가 아는 로봇의 유일한 진실."""

    state: RobotState
    traffic_control: bool = Field(default=False, description="점유 존 경로 차단을 지원하는 클라이언트")
    sub_state: Optional[BusySubState] = Field(
        default=None, description="state == BUSY 일 때만 값이 있다. 그 외에는 반드시 None"
    )
    mode: OperatingMode = Field(
        default=OperatingMode.AUTO, description="auto/manual 토글. MANUAL 이면 job 을 받지 않는다"
    )
    paused: bool = Field(default=False, description="일시정지 여부. job 은 유지된다")
    pause_source: Optional[PauseSource] = Field(
        default=None, description="일시정지를 건 주체. paused 가 True 일 때만 값이 있다"
    )

    pose: Pose
    velocity: float = Field(default=0.0, description="현재 속도 m/s")

    width: float = Field(default=0.5, gt=0, description="로봇 폭 (m). 뷰어가 실제 크기로 그릴 때 씀")
    length: float = Field(default=0.7, gt=0, description="로봇 길이 (m)")

    map_id: Optional[str] = Field(
        default=None, description="로봇이 현재 주행에 쓰는 맵 ID. FMS 가 매긴 전역 고유 id "
                                  "(map_uid) — SET_MAP 의 map_id params 로 받은 값을 그대로 "
                                  "돌려보낸다. 로봇은 이 이름만 보고 맵을 판별한다"
    )
    map_version: Optional[str] = Field(
        default=None, description="그 맵의 버전 (번들 콘텐츠 해시). map_id 가 있으면 함께 있어야 한다. "
                                  "FMS 는 이 값이 배정 맵 활성 버전과 같은 로봇에게만 job 을 준다"
    )

    localization: LocalizationState = Field(
        default=LocalizationState.UNLOCALIZED,
        description="자기 위치를 아는가. LOCALIZED 가 아니면 pose 를 믿을 수 없고 job 도 받지 않는다",
    )
    localization_score: float = Field(
        default=0.0, ge=0, le=1, description="마지막 스캔 매칭 점수 (0~1). 강제 로컬라이징이면 1"
    )

    local_path: list[Point] = Field(
        default_factory=list,
        description="목적지까지 실제로 밟을 남은 경유점들 (장애물 회피 경로 포함). "
                     "로봇이 스스로 계획한 값이며 FMS 가 준 원본 오더 노드와 다를 수 있다",
    )

    last_node_id: str = Field(description="마지막으로 통과한 노드")
    last_node_sequence_id: int = Field(default=0, ge=0)

    order_id: Optional[str] = None
    order_update_id: int = Field(default=0, ge=0)
    node_states: list[NodeProgress] = Field(
        default_factory=list, description="아직 도달하지 않은 노드들"
    )
    action_states: list[ActionProgress] = Field(default_factory=list)

    battery: BatteryInfo
    errors: list[ErrorInfo] = Field(default_factory=list)
    loads: list[LoadInfo] = Field(
        default_factory=list,
        description="지금 싣고 있는 적재물 (PICK/DROP 완료 기준). 보고하지 않는 구형 클라이언트는 빈 목록",
    )

    detected_obstacles: list[ObstacleInfo] = Field(
        default_factory=list,
        description="현재 센서 감지범위 안의 동적 장애물만. 로봇마다 독립적으로 감지하므로 "
                    "같은 물리적 장애물이라도 로봇마다 다르게(또는 아예 안) 보일 수 있다",
    )

    @model_validator(mode="after")
    def _check_state_consistency(self) -> "State":
        if self.state == RobotState.BUSY and self.sub_state is None:
            raise ValueError("state 가 BUSY 면 sub_state 가 있어야 한다")
        if self.state != RobotState.BUSY and self.sub_state is not None:
            raise ValueError("sub_state 는 state == BUSY 일 때만 값을 가진다")
        if self.paused != (self.pause_source is not None):
            raise ValueError("paused 와 pause_source 는 함께 설정돼야 한다")
        if (self.map_id is None) != (self.map_version is None):
            raise ValueError("map_id 와 map_version 은 함께 설정돼야 한다")
        return self

    @property
    def display_state(self) -> str:
        """
        사람이 읽을 상태 한 줄. 뷰어와 로봇 제어판이 같은 문자열을 쓰도록 여기 둔다.
        축이 넷이라 값 하나만 봐서는 상황을 알 수 없다.

            BUSY/MOVING
            BUSY/WAITING (PAUSED:LOCAL)
            EMERGENCY
            IDLE [MANUAL]
        """
        label = self.state.value
        if self.sub_state is not None:
            label = f"{label}/{self.sub_state.value}"
        if self.paused and self.pause_source is not None:
            label += f" (PAUSED:{self.pause_source.value})"
        if self.mode == OperatingMode.MANUAL:
            label += " [MANUAL]"
        if self.localization != LocalizationState.LOCALIZED:
            label += f" [{self.localization.value}]"
        return label

    @property
    def is_available(self) -> bool:
        """
        새 작업을 받을 수 있는 상태인가. FMS 할당기는 이 술어만 본다.

        접속 여부(ConnectionState)는 다른 토픽이라 여기 없다 — FMS 가 이 값과
        connection 을 함께 보고 최종 판단한다.
        """
        return (
            self.state == RobotState.IDLE
            and self.mode == OperatingMode.AUTO
            and not self.paused
            and self.order_id is None
            and self.localization == LocalizationState.LOCALIZED
            and not any(e.level == ErrorLevel.FATAL for e in self.errors)
        )


# =============================================================================
# Connection : Robot -> FMS  (MQTT LWT, retain=True)
# =============================================================================

class Connection(FmsMessage):
    """
    접속 상태. 로봇이 붙을 때 ONLINE 을 발행하고,
    브로커에 CONNECTION_BROKEN 을 LWT 로 등록해 둔다.
    프로세스가 강제 종료되면 브로커가 대신 발행한다.
    """

    connection_state: ConnectionState


# =============================================================================
# InstantAction : FMS -> Robot
# =============================================================================

class InstantAction(FmsMessage):
    """오더와 무관하게 즉시 처리해야 하는 명령."""

    action_id: str
    action_type: InstantActionType
    params: dict[str, float | str | bool] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_params(self) -> "InstantAction":
        if self.action_type == InstantActionType.INIT_POSITION:
            for key in ("x", "y"):
                v = self.params.get(key)
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise ValueError(f"INIT_POSITION 은 숫자 params.{key} 가 필요하다")
            th = self.params.get("theta", 0.0)
            if isinstance(th, bool) or not isinstance(th, (int, float)):
                raise ValueError("INIT_POSITION params.theta 는 숫자")
        return self


# =============================================================================
# Factsheet : Robot -> FMS  (retain=True, 접속할 때 한 번)
# =============================================================================

class Factsheet(FmsMessage):
    """로봇 사양 보고. 바뀌지 않는 값이라 State 에 싣지 않고 retained 토픽으로 한 번만 낸다.

    FMS 는 이걸로 후보를 거른다 (지원 액션). 보고하지 않는 구형 클라이언트는 State 값으로 대신 판단한다.
    """

    model: str = "unknown"
    width: float = Field(default=0.5, gt=0)
    length: float = Field(default=0.7, gt=0)
    max_speed: float = Field(default=1.0, gt=0, description="최고 속도 m/s")
    trays: int = Field(default=0, ge=0, description="적재 칸 수")
    actions: list[ActionType] = Field(default_factory=list, description="수행할 수 있는 액션")
    protocol_version: str = PROTOCOL_VERSION
    traffic_control: bool = Field(default=False, description="점유 존 경로 차단 지원")
    reports_loads: bool = Field(default=False, description="State.loads 를 보고하는가")


# =============================================================================
# 토픽 헬퍼
# =============================================================================

TOPIC_PREFIX = "fms/v1"


def topic_order(robot_id: str) -> str:
    return f"{TOPIC_PREFIX}/{robot_id}/order"


def topic_state(robot_id: str) -> str:
    return f"{TOPIC_PREFIX}/{robot_id}/state"


def topic_connection(robot_id: str) -> str:
    return f"{TOPIC_PREFIX}/{robot_id}/connection"


def topic_instant(robot_id: str) -> str:
    return f"{TOPIC_PREFIX}/{robot_id}/instant"


def topic_factsheet(robot_id: str) -> str:
    return f"{TOPIC_PREFIX}/{robot_id}/factsheet"


def topic_physics(robot_id: str) -> str:
    """로봇 물리 디버그 토픽. 프로토콜이 아니라 뷰어 전용이다 (State 는 extra=forbid 라 필드를 못 더한다).
    FMS 는 읽을 필요가 없고 스키마를 맞출 필요도 없다. 페이로드는 pydantic 으로 검증하지 않고 dict 로 쓴다."""
    return f"{TOPIC_PREFIX}/{robot_id}/physics"


TOPIC_STATE_ALL = f"{TOPIC_PREFIX}/+/state"
TOPIC_CONNECTION_ALL = f"{TOPIC_PREFIX}/+/connection"
TOPIC_FACTSHEET_ALL = f"{TOPIC_PREFIX}/+/factsheet"
TOPIC_PHYSICS_ALL = f"{TOPIC_PREFIX}/+/physics"
