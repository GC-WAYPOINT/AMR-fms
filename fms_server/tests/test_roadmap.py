"""로드맵 생성·보존·경로 탐색 계약. 실제 SQLite 및 주행 격자로 검증한다."""
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest

from common.map_model import MapMetadata, MapModel
from fms_server.mapkit.roadmap import generate, line_cells, validate_geometry, walkable
from fms_server.planner import NoPathError, Planner
from fms_server.roadmaps import Edge, Node, Roadmap, RoadmapError, RoadmapNotFound, RoadmapStore, components
from fms_server.appdb import AppDb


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
    path = Planner(graph).plan('map', 'A', 'B')
    assert path[0] == graph.locations['A'] and path[-1] == graph.locations['B']
    assert len(path) >= 4
    assert any(Planner(graph).nodes[n].y < 1 or Planner(graph).nodes[n].y > 5 for n in path)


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


@pytest.mark.parametrize('blocked', [False, True])
def test_coarse_disconnect_is_bridged_only_when_original_grid_connects(blocked):
    grid = np.zeros((40, 80), dtype=np.uint8)
    grid[5:35, 5:30] = grid[5:35, 50:75] = 255
    grid[19:22, 25:55] = 255
    if blocked:
        grid[:, 37:43] = 0
    m = model(grid)
    m.metadata.resolution = 0.05  # 0.1m 축소가 폭 1칸의 주행 연결부를 지운다.
    locs = [location(m, 'A', 17, 20), location(m, 'B', 62, 20)]
    graph = generate(m, 'map', 'v1', locs, robot_width=0.1)
    if blocked:
        assert len(components(graph)) == 2
        with pytest.raises(RoadmapError):
            validate_geometry(graph, m)
    else:
        assert not graph.warnings
        assert len(components(graph)) == 1
        validate_geometry(graph, m)
        assert Planner(graph).plan('map', 'A', 'B', robot_width=0.1)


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


def diamond():
    nodes = [Node(node_id=n, x=x, y=y) for n, x, y in [('a', 0, 0), ('b', 1, 0), ('c', 1, 1), ('d', 2, 0)]]
    edges = [Edge(edge_id=n, from_node=a, to_node=b, length=length, width=1)
             for n, a, b, length in [('ab', 'a', 'b', 1), ('bd', 'b', 'd', 1),
                                      ('ac', 'a', 'c', math.sqrt(2)), ('cd', 'c', 'd', math.sqrt(2))]]
    return Roadmap(map_id='m', map_version='v1', nodes=nodes, edges=edges)


def test_astar_shortest_and_congestion_detour():
    p = Planner(diamond())
    assert p.plan('m', 'a', 'd') == ['a', 'b', 'd']
    assert p.plan('m', 'a', 'd', edge_delays={'ab': 10}) == ['a', 'c', 'd']
    assert p.plan('m', 'a', 'd') == ['a', 'b', 'd']  # 예측 스냅샷을 그래프에 저장하지 않는다.


def test_oneway_width_speed_and_no_path():
    g = diamond()
    g.edges = g.edges[:2]
    g.edges[0].direction = 'ONEWAY'
    p = Planner(g)
    assert p.plan('m', 'a', 'd') == ['a', 'b', 'd']
    with pytest.raises(NoPathError):
        p.plan('m', 'd', 'a')
    with pytest.raises(NoPathError):
        p.plan('m', 'a', 'd', robot_width=1.1)
    with pytest.raises(NoPathError):
        p.plan('m', 'missing', 'd')
    assert p.plan('m', 'a', 'a') == ['a']
    g = diamond()
    g.edges[0].speed_limit = 0.1
    assert Planner(g).plan('m', 'a', 'd') == ['a', 'c', 'd']


@pytest.mark.parametrize('value', [-1, math.inf, math.nan])
def test_invalid_prediction_cost_is_rejected(value):
    with pytest.raises(RoadmapError):
        Planner(diamond()).plan('m', 'a', 'd', edge_delays={'ab': value})


def test_custom_cost_keeps_optimality_even_below_distance():
    assert Planner(diamond()).plan('m', 'a', 'd', lambda e: 0.1 if e.edge_id in ('ac', 'cd') else 1) == ['a', 'c', 'd']


def test_planner_uses_graph_snapshot():
    g = diamond()
    p = Planner(g)
    g.edges.clear()
    assert p.plan('m', 'a', 'd') == ['a', 'b', 'd']


def test_save_geometry_rejects_faked_corridor_width(loop_map):
    graph = generate(loop_map, 'map', 'v1')
    graph.edges[0].width = 100
    with pytest.raises(RoadmapError, match='폭'):
        validate_geometry(graph, loop_map)


def test_unknown_edge_id_and_map_are_rejected():
    p = Planner(diamond())
    with pytest.raises(RoadmapError):
        p.plan('m', 'a', 'd', edge_delays={'old-edge': 10})
    with pytest.raises(NoPathError):
        p.plan('wrong-map', 'a', 'd')


def test_store_can_use_inf01_shared_transaction_without_closing_it(tmp_path, loop_map):
    db = AppDb(tmp_path)
    try:
        graph = generate(loop_map, 'map', 'v1')
        store = RoadmapStore(tmp_path, app_db=db)
        store.save(graph)
        assert store.load('map', 'v1') == graph
        assert db.query('SELECT count(*) FROM roadmap_node')[0][0] == len(graph.nodes)
        assert db.query('PRAGMA foreign_keys')[0][0] == 1
    finally:
        db.close()


def test_store_constructor_does_not_commit_callers_transaction(tmp_path):
    db = AppDb(tmp_path)
    try:
        with pytest.raises(RuntimeError, match='rollback'):
            with db.transaction() as connection:
                connection.execute("INSERT INTO item (item_code,name) VALUES ('PENDING','임시')")
                RoadmapStore(tmp_path, app_db=db)
                assert connection.in_transaction
                raise RuntimeError('rollback')
        assert db.query("SELECT * FROM item WHERE item_code='PENDING'") == []
    finally:
        db.close()


def test_canonical_node_edge_rows_work_without_optional_metadata(tmp_path):
    db = AppDb(tmp_path)
    try:
        with db.transaction() as connection:
            connection.executemany('INSERT INTO roadmap_node '
                                   '(map_id,map_version,node_id,x,y,node_type,source) '
                                   "VALUES (?,?,?,?,?,'PASS','AUTO')",
                                   [('m', 'v1', 'a', 0, 0), ('m', 'v1', 'b', 1, 0)])
            connection.execute('INSERT INTO roadmap_edge '
                               '(map_id,map_version,edge_id,from_node,to_node,length,width,direction,source) '
                               "VALUES ('m','v1','ab','a','b',1,1,'BIDIRECTIONAL','AUTO')")
        graph = RoadmapStore(tmp_path, app_db=db).load('m', 'v1')
        assert Planner(graph).plan('m', 'a', 'b') == ['a', 'b']
        assert not graph.use_for_jobs
        assert db.query('SELECT * FROM roadmap_metadata') == []
    finally:
        db.close()


def test_store_does_not_write_to_previous_registry_db(tmp_path, loop_map):
    db = AppDb(tmp_path/'previous')
    try:
        graph = generate(loop_map, 'map', 'v1')
        store = RoadmapStore(tmp_path/'current', app_db=db)
        store.save(graph)
        assert store.load('map', 'v1') == graph
        assert db.query('SELECT count(*) FROM roadmap_node')[0][0] == 0
    finally:
        db.close()


def test_shared_graph_and_business_writes_do_not_lose_rows(tmp_path, loop_map):
    db = AppDb(tmp_path)
    try:
        graph = generate(loop_map, 'map', 'v1')
        store = RoadmapStore(tmp_path, app_db=db)

        def graph_writes():
            for _ in range(8):
                store.save(graph)
                assert store.load('map', 'v1') == graph

        def item_writes():
            for i in range(8):
                with db.transaction() as connection:
                    connection.execute('INSERT INTO item (item_code,name) VALUES (?,?)', (f'PART-{i}', '부품'))

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(graph_writes), pool.submit(item_writes)]
            for future in futures:
                future.result()
        assert db.query('SELECT count(*) FROM item')[0][0] == 8
        assert store.load('map', 'v1') == graph
    finally:
        db.close()


@pytest.mark.parametrize('metadata, expected', [
    ({}, False),
    ({'use_for_jobs': False}, False),
    ({'use_for_jobs': True}, True),
    ({'use_for_jobs': 'false'}, False),
    ({'use_for_jobs': 'true'}, True),
])
def test_routing_flag_preserves_default_and_boolean_parsing(tmp_path, metadata, expected):
    import json
    db = AppDb(tmp_path)
    try:
        with db.transaction() as connection:
            connection.execute('INSERT INTO roadmap_metadata (map_id,map_version,payload) VALUES (?,?,?)',
                               ('m', 'v1', json.dumps({'map_id': 'm', 'map_version': 'v1', **metadata})))
        assert RoadmapStore(tmp_path, app_db=db).is_enabled_for_jobs('m', 'v1') is expected
    finally:
        db.close()


def test_routing_flag_is_scoped_to_map_version(tmp_path):
    db = AppDb(tmp_path)
    try:
        store = RoadmapStore(tmp_path, app_db=db)
        graph = diamond().model_copy(update={'use_for_jobs': True})
        store.save(graph)
        assert store.is_enabled_for_jobs('m', 'v1')
        assert not store.is_enabled_for_jobs('m', 'v2')
        assert not store.is_enabled_for_jobs('other', 'v1')
    finally:
        db.close()


def test_disabled_large_graph_routing_flag_reads_only_metadata(tmp_path):
    db = AppDb(tmp_path)
    try:
        count = 2500
        graph = Roadmap(map_id='large', map_version='v1',
                        nodes=[Node(node_id=f'n{i}', x=i, y=0) for i in range(count)],
                        edges=[Edge(edge_id=f'e{i}', from_node=f'n{i}', to_node=f'n{i+1}',
                                    length=1, width=1) for i in range(count-1)])
        store = RoadmapStore(tmp_path, app_db=db)
        store.save(graph)
        statements = []
        with db.transaction() as connection:
            connection.set_trace_callback(statements.append)
        try:
            assert not store.is_enabled_for_jobs('large', 'v1')
        finally:
            with db.transaction() as connection:
                connection.set_trace_callback(None)
        selects = [sql for sql in statements if sql.lstrip().upper().startswith('SELECT')]
        assert len(selects) == 1
        assert 'roadmap_metadata' in selects[0]
        assert not any('roadmap_node' in sql or 'roadmap_edge' in sql for sql in statements)
        assert not any('CREATE TABLE' in sql.upper() for sql in statements)
        assert db.query('SELECT count(*) FROM roadmap_node')[0][0] == count
        assert db.query('SELECT count(*) FROM roadmap_edge')[0][0] == count-1
    finally:
        db.close()
