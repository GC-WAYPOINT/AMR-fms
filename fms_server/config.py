"""FMS 서버 설정.

환경변수로 덮어쓸 수 있다 (배포/CI 에서). 기본값은 로컬 개발 기준.
pydantic-settings 를 쓰지 않는 이유: 의존성 하나 아끼려고. 필드가 몇 개 안 된다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_str(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _env_int(key: str, default: int) -> int:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"환경변수 {key} 가 정수가 아니다: {raw!r}") from None


def _env_float(key: str, default: float) -> float:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"환경변수 {key} 가 실수가 아니다: {raw!r}") from None


@dataclass(frozen=True)
class Settings:
    # MQTT 브로커
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_keepalive: int = 30
    mqtt_client_id: str = "fms-server"

    # FMS 영속 데이터(=맵 저장소) 루트. site 등록 정보 + 맵 번들이 여기 쌓인다.
    #   {data_root}/sites/{site_id}/site.json
    #   {data_root}/sites/{site_id}/maps/{map_id}/{version}/...
    data_root: str = "fms_server/maps"

    # 로봇이 맵을 받으러 올 때 쓸 FMS 의 외부 접근 주소 (SET_MAP 의 url 조립용).
    # 로봇과 다른 PC 에 FMS 가 있으면 그 PC 의 IP 로 바꿔야 한다.
    public_url: str = "http://localhost:8000"

    # state 가 이 시간(초) 넘게 안 오면 로봇을 STALE 로 본다.
    # 로봇 state 주기가 200ms 이므로 3초면 15프레임 유실에 해당한다.
    robot_stale_after: float = 3.0

    # MQTT 연결 실패해도 서버는 뜬다. 재연결은 paho 가 자동으로 한다.
    mqtt_required: bool = False

    # 가상 엘리베이터를 FMS 안에서 돌린다 (기본 켜짐). 실제 제어기나 외부 tools/elevator_sim.py 를 쓸 때만 0.
    elevator_sim: bool = True

    # 가상 자동문을 FMS 안에서 돌린다 (기본 켜짐). 실제 문 제어기를 쓸 때만 0.
    door_sim: bool = True

    # 맵 전역 장애물 레지스트리 ([docs/traffic.md] "막힌 통로 우회"). 로봇이 보고한 정지 장애물을 맵 단위로 모아
    # 두고 경로 선택에 반영한다.
    obstacle_ttl: float = 300.0         # 등록 유지 시간 (초). 다시 보고되면 연장한다
    obstacle_confirm: float = 30.0      # 같은 자리에서 이 시간(초) 계속 보여야 등록한다 (움직이는 장애물 제외)
    obstacle_view_range: float = 1.0    # 로봇이 이 거리 안인데 장애물이 안 보이면 치워진 것으로 본다 (m)
    reroute_wait: float = 15.0          # 장애물 때문에 이 시간(초) 서 있으면 재경로를 시도한다
    reroute_max: int = 3                # 작업 하나당 재경로 최대 횟수

    # 이벤트 로그(events.db) 보존 기간 (일). 0 이하면 지우지 않는다.
    event_retention_days: float = 30.0

    # AI 추론은 실패해도 규칙 기반 값으로 대체한다.
    ai_dir: str = "models"
    ai_dataset_dir: str = "datasets"
    ai_timeout_ms: float = 100.0
    ai_breaker_after: int = 3        # 60 초 안에 제한 시간 초과가 이만큼이면 60 초 동안 규칙값만 쓴다
    ai_anomaly: bool = True

    # 인증 (기본 꺼짐). 켜면 REST·WebSocket 에 API 키가 필요하다. fms_server/auth.py 참고.
    auth: bool = False
    admin_key: str = ""       # 키가 하나도 없을 때 등록할 admin 키 (없으면 무작위로 만들어 로그에 찍는다)
    robot_token: str = ""     # 있으면 로봇의 맵 번들 GET 에 ?token= 이 필요하다 (SET_MAP URL 에 붙여 준다)

    # AI Copilot (FR-U-21, docs/copilot.md). 키는 서버 환경 변수로만 둔다 (응답·로그에 싣지 않는다).
    copilot_enabled: bool = False
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = "claude-haiku-5-5"
    copilot_timeout_s: float = 10.0

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            mqtt_host=_env_str("FMS_MQTT_HOST", cls.mqtt_host),
            mqtt_port=_env_int("FMS_MQTT_PORT", cls.mqtt_port),
            mqtt_keepalive=_env_int("FMS_MQTT_KEEPALIVE", cls.mqtt_keepalive),
            mqtt_client_id=_env_str("FMS_MQTT_CLIENT_ID", cls.mqtt_client_id),
            data_root=_env_str("FMS_DATA_ROOT", cls.data_root),
            public_url=_env_str("FMS_PUBLIC_URL", cls.public_url).rstrip("/"),
            robot_stale_after=_env_float("FMS_ROBOT_STALE_AFTER", cls.robot_stale_after),
            mqtt_required=_env_str("FMS_MQTT_REQUIRED", "0") not in ("0", "", "false", "False"),
            elevator_sim=_env_str("FMS_ELEVATOR_SIM", "1") not in ("0", "false", "False", "no", "off"),
            door_sim=_env_str("FMS_DOOR_SIM", "1") not in ("0", "false", "False", "no", "off"),
            obstacle_ttl=_env_float("FMS_OBSTACLE_TTL", cls.obstacle_ttl),
            obstacle_confirm=_env_float("FMS_OBSTACLE_CONFIRM", cls.obstacle_confirm),
            obstacle_view_range=_env_float("FMS_OBSTACLE_VIEW_RANGE", cls.obstacle_view_range),
            reroute_wait=_env_float("FMS_REROUTE_WAIT", cls.reroute_wait),
            reroute_max=_env_int("FMS_REROUTE_MAX", cls.reroute_max),
            event_retention_days=_env_float("FMS_EVENT_RETENTION_DAYS", cls.event_retention_days),
            ai_dir=_env_str("FMS_AI_DIR", cls.ai_dir),
            ai_dataset_dir=_env_str("FMS_AI_DATASET_DIR", cls.ai_dataset_dir),
            ai_timeout_ms=_env_float("FMS_AI_TIMEOUT_MS", cls.ai_timeout_ms),
            ai_breaker_after=int(_env_float("FMS_AI_BREAKER_AFTER", cls.ai_breaker_after)),
            ai_anomaly=_env_str("FMS_AI_ANOMALY", "1") not in ("0", "", "false", "False", "no", "off"),
            auth=_env_str("FMS_AUTH", "0") not in ("0", "", "false", "False", "no", "off"),
            admin_key=_env_str("FMS_ADMIN_KEY", ""),
            robot_token=_env_str("FMS_ROBOT_TOKEN", ""),
            copilot_enabled=_env_str("COPILOT_ENABLED", "0") not in ("0", "", "false", "False", "no", "off"),
            llm_api_key=_env_str("LLM_API_KEY", ""),
            llm_model=_env_str("LLM_MODEL", cls.llm_model),
            copilot_timeout_s=_env_float("COPILOT_TIMEOUT_S", cls.copilot_timeout_s),
        )


settings = Settings.from_env()
