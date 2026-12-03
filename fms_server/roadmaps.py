"""맵 버전별 로드맵 계약·sqlite 저장. 기존 맵/작업 JSON은 변경하지 않는다."""
from __future__ import annotations

import json
import math
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from fms_server.appdb import AppDb


class RoadmapError(ValueError):
    pass


class RoadmapNotFound(RoadmapError):
    pass


class Node(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    node_id: str = Field(min_length=1, max_length=128)
    x: float
    y: float
    node_type: Literal['JUNCTION', 'ENTRY', 'WORK', 'CHARGER', 'PARKING', 'PASS'] = 'PASS'
    is_dead_end: bool = False
    capacity: int = Field(default=1, ge=1)
    source: Literal['AUTO', 'MANUAL'] = 'AUTO'


class Edge(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    edge_id: str = Field(min_length=1, max_length=128)
    from_node: str
    to_node: str
    length: float = Field(gt=0)
    width: float = Field(gt=0)
    direction: Literal['BIDIRECTIONAL', 'ONEWAY'] = 'BIDIRECTIONAL'
    single_occupancy: bool = False
    speed_limit: float | None = Field(default=None, gt=0)
    source: Literal['AUTO', 'MANUAL'] = 'AUTO'


class Roadmap(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    map_id: str = Field(min_length=1)
    map_version: str = Field(min_length=1)
    robot_width: float = Field(default=0.5, gt=0)
    use_for_jobs: bool = False
    nodes: list[Node]
    edges: list[Edge]
    locations: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode='after')
    def references(self):
        ids = {n.node_id for n in self.nodes}
        if len(ids) != len(self.nodes) or len({e.edge_id for e in self.edges}) != len(self.edges):
            raise ValueError('노드/엣지 ID가 중복됩니다.')
        positions = {n.node_id: n for n in self.nodes}
        for e in self.edges:
            if e.from_node not in ids or e.to_node not in ids or e.from_node == e.to_node:
                raise ValueError('엣지의 노드 참조가 잘못되었습니다.')
            a, b = positions[e.from_node], positions[e.to_node]
            if e.length + 1e-6 < math.hypot(a.x-b.x, a.y-b.y):
                raise ValueError('엣지 길이는 두 노드 사이 직선 거리 이상이어야 합니다.')
        if any(v not in ids for v in self.locations.values()):
            raise ValueError('목적지 노드가 없습니다.')
        return self


def components(graph: Roadmap) -> list[set[str]]:
    adjacency = {n.node_id: set() for n in graph.nodes}
    for e in graph.edges:
        adjacency[e.from_node].add(e.to_node)
        adjacency[e.to_node].add(e.from_node)
    result, seen = [], set()
    for node in adjacency:
        if node in seen:
            continue
        group, todo = set(), [node]
        while todo:
            current = todo.pop()
            if current in group:
                continue
            group.add(current)
            todo.extend(adjacency[current] - group)
        seen.update(group)
        result.append(group)
    return result


class RoadmapStore:
    """FR-A-08 저장 계층. Data.sql과 AppDb의 fms.db·트랜잭션을 사용한다."""
    def __init__(self, data_root: str | Path, app_db=None):
        self.path = Path(data_root) / 'fms.db'
        # fixture가 registry를 바꾼 경우 이전 앱 DB에 쓰지 않는다.
        self.app_db = (app_db if app_db is not None and
                       Path(app_db.path).resolve() == self.path.resolve() else None)

    @contextmanager
    def _connect(self):
        # 서버에서는 lifespan의 단일 연결을 공유한다. 독립 시험/CLI도 같은 AppDb로 연다.
        owner = self.app_db or AppDb(self.path.parent)
        try:
            with owner.transaction() as db:
                yield db
        finally:
            if self.app_db is None:
                owner.close()

    def save(self, graph: Roadmap):
        with self._connect() as db:
            # 자식 엣지를 먼저 삭제한다. 다른 맵 버전은 보존한다.
            key = graph.map_id, graph.map_version
            db.execute('DELETE FROM roadmap_edge WHERE map_id=? AND map_version=?', key)
            db.execute('DELETE FROM roadmap_node WHERE map_id=? AND map_version=?', key)
            db.executemany('INSERT INTO roadmap_node '
                           '(map_id,map_version,node_id,x,y,node_type,is_dead_end,capacity,source) '
                           'VALUES (?,?,?,?,?,?,?,?,?)', [
                (*key, n.node_id, n.x, n.y, n.node_type, n.is_dead_end, n.capacity, n.source)
                for n in graph.nodes])
            db.executemany('INSERT INTO roadmap_edge '
                           '(map_id,map_version,edge_id,from_node,to_node,length,width,direction,'
                           'single_occupancy,speed_limit,source) VALUES (?,?,?,?,?,?,?,?,?,?,?)', [
                (*key, e.edge_id, e.from_node, e.to_node, e.length, e.width, e.direction,
                 e.single_occupancy, e.speed_limit, e.source) for e in graph.edges])
            db.execute('INSERT OR REPLACE INTO roadmap_metadata (map_id,map_version,payload) VALUES (?,?,?)',
                       (*key, graph.model_dump_json(exclude={'nodes', 'edges'})))

    def load(self, map_id: str, version: str) -> Roadmap:
        with self._connect() as db:
            row = db.execute('SELECT payload FROM roadmap_metadata WHERE map_id=? AND map_version=?',
                             (map_id, version)).fetchone()
            # 공용 스키마의 노드·엣지만 등록된 그래프도 읽는다. 작업 적용은 명시적으로 켜야 한다.
            body = json.loads(row['payload']) if row else dict(map_id=map_id, map_version=version)
            for table, field in [('roadmap_node', 'nodes'), ('roadmap_edge', 'edges')]:
                body[field] = [{k: v for k, v in dict(r).items() if k not in ('map_id', 'map_version')}
                               for r in db.execute(f'SELECT * FROM {table} WHERE map_id=? AND map_version=?',
                                                   (map_id, version))]
            if row is None and not body['nodes']:
                raise RoadmapNotFound('이 맵 버전에 저장된 로드맵이 없습니다.')
        return Roadmap.model_validate(body)
