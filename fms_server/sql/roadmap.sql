-- FR-A-07: design-doc v1.7 Data.sql의 로드맵 테이블. 기존 JSON/events.db는 유지한다.
CREATE TABLE IF NOT EXISTS roadmap_node (
 map_id TEXT NOT NULL, map_version TEXT NOT NULL, node_id TEXT NOT NULL,
 x REAL NOT NULL, y REAL NOT NULL,
 node_type TEXT NOT NULL CHECK(node_type IN ('JUNCTION','ENTRY','WORK','CHARGER','PARKING','PASS')),
 is_dead_end INTEGER NOT NULL DEFAULT 0, capacity INTEGER NOT NULL DEFAULT 1,
 source TEXT NOT NULL CHECK(source IN ('AUTO','MANUAL')), PRIMARY KEY(map_id,map_version,node_id)
);
CREATE TABLE IF NOT EXISTS roadmap_edge (
 map_id TEXT NOT NULL, map_version TEXT NOT NULL, edge_id TEXT NOT NULL,
 from_node TEXT NOT NULL, to_node TEXT NOT NULL, length REAL NOT NULL,
 width REAL NOT NULL, direction TEXT NOT NULL CHECK(direction IN ('BIDIRECTIONAL','ONEWAY')),
 single_occupancy INTEGER NOT NULL DEFAULT 0,
 speed_limit REAL, source TEXT NOT NULL CHECK(source IN ('AUTO','MANUAL')), PRIMARY KEY(map_id,map_version,edge_id),
 FOREIGN KEY(map_id,map_version,from_node) REFERENCES roadmap_node(map_id,map_version,node_id) ON DELETE CASCADE,
 FOREIGN KEY(map_id,map_version,to_node) REFERENCES roadmap_node(map_id,map_version,node_id) ON DELETE CASCADE
);
-- 초안 생성에 사용한 차체 폭·목적지 매핑. 그래프 테이블의 컬럼 계약은 변경하지 않는다.
CREATE TABLE IF NOT EXISTS roadmap_metadata (
 map_id TEXT NOT NULL, map_version TEXT NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(map_id,map_version)
);
