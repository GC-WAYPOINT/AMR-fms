"""로드맵 생성·보존·경로 탐색 계약. 실제 SQLite 및 주행 격자로 검증한다."""
import math
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest

from common.map_model import MapMetadata, MapModel
from fms_server.mapkit.roadmap import generate, line_cells, validate_geometry, walkable
from fms_server.roadmaps import Edge, Node, Roadmap, RoadmapError, RoadmapNotFound, RoadmapStore, components


def model(grid):
    h, w = grid.shape
    m = MapModel(MapMetadata(image='memory.png', resolution=0.1, origin_x=-3, origin_y=-2,
                             width_px=w, height_px=h))
    m._grid = grid.astype(np.uint8)
    return m


def location(m, name, px, py):
    x, y = m.pixel_to_world(px, py)
    return SimpleNamespace(name=name, x=x, y=y, type='waypoint')


@pytest.fixture
def loop_map():
    grid = np.zeros((100, 140), dtype=np.uint8)
    grid[10:90, 10:130] = 255
    grid[30:70, 35:105] = 0
    return model(grid)


@pytest.mark.parametrize('shape', ['straight', 'tee', 'cross', 'elbow', 'loop'])
def test_generation_geometry_and_length(shape):
    g = np.zeros((90, 110), dtype=np.uint8)
    g[35:55, 5:105] = 255
    if shape in ('tee', 'cross'):
        g[5:(85 if shape == 'cross' else 45), 45:65] = 255
    if shape == 'elbow':
        g[10:55, 85:105] = 255
    if shape == 'loop':
        g[10:80, 10:100] = 255
        g[30:60, 35:75] = 0
    m = model(g)
    graph = generate(m, 'map', 'v1', robot_width=0.5, max_edge_len=1.2)
    assert graph.nodes and graph.edges
    assert len(components(graph)) == 1
    assert max(e.length for e in graph.edges) <= 1.2 + 1e-8
    validate_geometry(graph, m)
    assert graph == generate(m, 'map', 'v1', robot_width=0.5, max_edge_len=1.2)


def test_location_bindings_and_route_around_wall(loop_map):
    locs = [location(loop_map, 'A', 20, 50), location(loop_map, 'B', 120, 50)]
    graph = generate(loop_map, 'map', 'v1', locs)
    assert not graph.warnings
    assert set(graph.locations) == {'A', 'B'}
    validate_geometry(graph, loop_map)


def test_unknown_narrow_and_outside_are_blocked():
    g = np.zeros((40, 80), dtype=np.uint8)
    g[18:22, 2:78] = 255
    with pytest.raises(RoadmapError):
        generate(model(g), 'map', 'v1', robot_width=0.6)
    g[5:35, 5:75] = 128
    with pytest.raises(RoadmapError):
        generate(model(g), 'map', 'v1')


def test_disconnected_and_bad_location_are_not_silently_saved():
    g = np.zeros((50, 100), dtype=np.uint8)
    g[5:45, 5:40] = g[5:45, 60:95] = 255
    m = model(g)
    graph = generate(m, 'map', 'v1', [location(m, 'wall', 50, 25)])
    assert 'UNREACHABLE_LOCATION:wall' in graph.warnings
    assert len(components(graph)) == 2
    with pytest.raises(RoadmapError):
        validate_geometry(graph, m)


def test_supercover_rejects_corner_cut():
    cells = set(line_cells((0, 0), (1, 1)))
    assert cells == {(0, 0), (1, 0), (0, 1), (1, 1)}


def test_storage_restore_versions_and_atomic_rollback(tmp_path, loop_map):
    graph = generate(loop_map, 'map', 'v1')
    db = RoadmapStore(tmp_path)
    db.save(graph)
    db.save(graph.model_copy(update={'map_version': 'v2'}))
    assert RoadmapStore(tmp_path).load('map', 'v1') == graph
    assert db.load('map', 'v2').map_version == 'v2'
    broken = graph.model_copy(deep=True)
    broken.edges[0].from_node = 'does-not-exist'
    with pytest.raises(sqlite3.IntegrityError):
        db.save(broken)
    assert db.load('map', 'v1') == graph
    with pytest.raises(RoadmapNotFound):
        db.load('map', 'v3')
