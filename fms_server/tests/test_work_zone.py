"""작업 전용 구역(type=work): 저장(굽지 않음)과 ZonePlanner 경로 규칙."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from common.map_annotations import Zone, ZoneType, rectangle_polygon
from common.map_model import MapMetadata, MapModel
from common.schemas import Pose
from fms_server.tests.test_zones_api import BASE, rectangle, setup  # noqa: F401  (setup 은 fixture)
from fms_server.traffic import TrafficError, ZonePlanner, near_polygon

STATE = SimpleNamespace(width=0.5, length=0.7)


def work_zone(x, y, width, height):
    return Zone(zone_id='w1', type=ZoneType.WORK, polygon=rectangle_polygon(x, y, width, height))


@pytest.fixture
def model(tmp_path):
    from PIL import Image
    Image.new('L', (100, 60), 255).save(tmp_path / 'grid.png')
    meta = MapMetadata(name='hall', image='grid.png', resolution=0.1, origin_x=0, origin_y=0,
                       width_px=100, height_px=60)
    return MapModel(meta, base_dir=tmp_path)


def pose(x, y):
    return Pose(x=x, y=y, theta=0)


def entered(points, zone, margin=0.0):
    """경로 폴리라인이 구역(+margin)에 들어가는가"""
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        t = np.linspace(0, 1, 200)
        if near_polygon(zone.polygon, ax + (bx - ax) * t, ay + (by - ay) * t, margin).any():
            return True
    return False


def test_path_goes_around_closed_work_zone(model):
    zone = work_zone(4, 0, 2, 4)
    planner = ZonePlanner(model, [], STATE, [zone])
    assert not entered(planner.path(pose(1, 2), pose(9, 2)), zone)
    # 같은 planner 를 다시 써도 구간마다 열림 여부가 다르다
    assert planner.path(pose(1, 2), pose(5, 2))[-1] == (5, 2)
    assert not entered(planner.path(pose(1, 2), pose(9, 2)), zone)


def test_path_leaves_work_zone_from_inside(model):
    zone = work_zone(4, 0, 2, 4)
    planner = ZonePlanner(model, [], STATE, [zone])
    assert planner.path(pose(5, 2), pose(9, 2))[-1] == (9, 2)
    assert planner.path(pose(3.8, 2), pose(1, 2))[-1] == (1, 2)   # 여유 띠 가장자리에서 출발


def test_no_other_way_is_an_error(model):
    planner = ZonePlanner(model, [], STATE, [work_zone(4, 0, 2, 6)])
    with pytest.raises(TrafficError):
        planner.path(pose(1, 2), pose(9, 2))


def test_api_stores_work_zone_without_baking(setup):  # noqa: F811
    client, store, version, _ = setup
    codes = store.load_map_model('hall').classify_grid().copy()
    r = client.post(BASE+'/zones', json=rectangle(version, 'work', name='작업대 구역'))
    assert r.status_code == 200, r.text
    assert store.load_annotations('hall').zones[-1].type is ZoneType.WORK
    assert np.array_equal(store.load_map_model('hall').classify_grid(), codes)
