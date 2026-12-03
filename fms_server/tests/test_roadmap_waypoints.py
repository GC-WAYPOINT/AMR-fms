"""전송 경유점 축소가 벽·회전·원래 작업을 생략하지 않는지 확인한다."""
import numpy as np

from common.map_model import MapMetadata, MapModel
from common.schemas import Pose
from fms_server.mapkit.roadmap import visible
from fms_server.roadmap_jobs import _waypoint_indices


def grid_model(free):
    h, w = free.shape
    return MapModel(MapMetadata(image='memory.png', resolution=0.01, origin_x=0, origin_y=0,
                                width_px=w, height_px=h))


def test_dense_straight_route_keeps_only_endpoints():
    free = np.ones((100, 1000), dtype=bool)
    model = grid_model(free)
    points = [Pose(x=x, y=0.5, theta=0) for x in (0.1, 1, 2, 3, 4, 5)]
    assert _waypoint_indices(points, model, free) == [0, 5]


def test_turn_and_return_are_preserved():
    free = np.ones((1000, 1000), dtype=bool)
    model = grid_model(free)
    points = [Pose(x=x, y=y, theta=0) for x, y in ((1, 1), (2, 1), (3, 1), (3, 2), (3, 3))]
    assert _waypoint_indices(points, model, free) == [0, 2, 4]
    back = [Pose(x=x, y=1, theta=0) for x in (1, 2, 1)]
    assert _waypoint_indices(back, model, free) == [0, 1, 2]


def test_small_deviation_cannot_cut_through_wall():
    free = np.ones((50, 50), dtype=bool)
    free[9:12, 19:22] = False
    model = grid_model(free)
    points = [Pose(x=x, y=y, theta=0) for x, y in ((0.1, 0.1), (0.2, 0.2), (0.3, 0.1))]
    selected = _waypoint_indices(points, model, free)
    assert selected == [0, 1, 2]
    for a, b in zip(selected, selected[1:]):
        assert visible(free, model.world_to_pixel(points[a].x, points[a].y),
                       model.world_to_pixel(points[b].x, points[b].y))


def test_original_endpoints_are_not_snapped_to_graph():
    free = np.ones((100, 1000), dtype=bool)
    model = grid_model(free)
    points = [Pose(x=x, y=y, theta=0.7) for x, y in ((0.123, 0.456), (1, 0.5), (3.321, 0.456))]
    selected = [points[i] for i in _waypoint_indices(points, model, free)]
    assert selected == [points[0], points[-1]]
