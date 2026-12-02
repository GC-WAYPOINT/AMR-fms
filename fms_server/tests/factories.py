"""테스트용 메시지 팩토리. 로봇이 보냈을 법한 최소 유효 페이로드를 만든다."""

from __future__ import annotations

import time
from unittest import mock

from common.schemas import (
    BatteryInfo,
    BusySubState,
    Connection,
    ConnectionState,
    LocalizationState,
    Pose,
    RobotState,
    State,
)


def make_state(
    robot_id: str = "AMR-001",
    state: RobotState = RobotState.IDLE,
    *,
    header_id: int = 1,
    x: float = 1.0,
    y: float = 2.0,
    order_id: str | None = None,
    battery: float = 90.0,
    map_id: str | None = None,
    map_version: str | None = None,
    localization: LocalizationState = LocalizationState.LOCALIZED,
) -> State:
    sub_state = BusySubState.MOVING if state == RobotState.BUSY else None
    return State(
        header_id=header_id,
        timestamp=time.time(),
        robot_id=robot_id,
        state=state,
        sub_state=sub_state,
        pose=Pose(x=x, y=y, theta=0.0),
        last_node_id="n0",
        order_id=order_id,
        battery=BatteryInfo(charge=battery),
        map_id=map_id,
        map_version=map_version,
        localization=localization,
        localization_score=1.0 if localization == LocalizationState.LOCALIZED else 0.0,
    )


def make_connection(
    robot_id: str = "AMR-001",
    connection_state: ConnectionState = ConnectionState.ONLINE,
    *,
    header_id: int = 1,
) -> Connection:
    return Connection(
        header_id=header_id,
        timestamp=time.time(),
        robot_id=robot_id,
        connection_state=connection_state,
    )


def upload_map(client, url: str, data: dict, files):
    """맵 업로드. `data["map_id"]` 가 아직 없는 맵이면 그 값을 새 맵의 id·이름으로 발급시킨다."""
    data = dict(data)
    map_id = data.get("map_id")
    if map_id is None or client.get(f"{url}/{map_id}").status_code == 200:
        return client.post(url, data=data, files=files)
    del data["map_id"]
    data["name"] = map_id
    with mock.patch("fms_server.api.sites.new_map_id", return_value=map_id):
        return client.post(url, data=data, files=files)
