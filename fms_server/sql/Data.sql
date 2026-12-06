-- WAYPOINT FMS schema v1.7 (sqlite 3) — Data.sql
-- 팀 지침(2026-12-02) 6절: MySQL 로 옮기지 않는다. 기존 JSON 파일 + events.db 는 유지하고
-- 신규 데이터(사용자·미션·재고·예약·로드맵·실험·AI 기록)만 이 스키마로 만든다.
-- 출발점: design-doc `설계서/Data.sql` (v1.0 MySQL DDL 을 tools/ddl_sqlite.py 로 변환한 초안).
--
-- 파일·연결 (INF-01, fms_server/appdb.py):
--   {FMS_DATA_ROOT}/fms.db 한 파일. 서버 시작 때 이 스크립트를 그대로 실행한다 (IF NOT EXISTS 라 몇 번 돌려도 같다).
--   단일 프로세스·worker 1개 전제라 연결 하나를 RLock 으로 나눠 쓴다. WAL, foreign_keys 는 연결마다 켠다.
--   스키마 버전은 PRAGMA user_version 으로 표시한다 (appdb.SCHEMA_VERSION).
--
-- 초안에서 바꾼 것 (현재 코드의 식별자에 맞춤):
--   job_id·pre_job_id        INTEGER → TEXT : 작업 id 는 "{site_id}-J0001" 문자열이다 (task.py).
--   station_location_id·location_id INTEGER → TEXT : location 은 정수 id 가 없고 현장 안에서 유일한 이름이 키다 (locations.json).
--   mission·container 에 site_id 추가 : location 이름은 현장마다 따로라 현장 없이는 가리킬 수 없다.
--   CREATE ... IF NOT EXISTS : 재시작 때마다 실행한다.
--   slot_lock·mission_job 추가 : location(JSON)의 reserved_mission_id, job(JSON)의 mission_id 를 대신한다 (FR-S-18).
--   job_dependency 미사용   : 선후관계는 jobs.json 의 depends_on 에 둔다 (FR-S-20). 작업과 같은 파일에 같이 저장해야
--                            작업만 있고 선행이 빠진 채로 배정되는 일이 없다. 재시도 시 선행 이전도 같은 저장소 안에서 한다.
--   관리자 시드 INSERT 제거 : 해시 자리 표시자('$2b$12$<설치 시 생성>')로는 로그인할 수 없다. 계정 생성은 사용자 관리 기능에서 한다.
--   시각 컬럼(*_at, locked_until) DATETIME → REAL : UTC 기준 Unix epoch 초(소수 = 밀리초 이하). events.db 의 ts 와 같은 단위라
--                            이벤트와 실험·AI 기록을 변환 없이 시간으로 엮는다. 기본값은 (julianday('now') - 2440587.5) * 86400.0
--                            (unixepoch('subsec') 과 같은 값, sqlite 3.42 미만에서도 동작).
--                            REST 응답의 *_at 은 기존 API(jobs·locations)처럼 ISO 8601 UTC 문자열로 바꿔 내보낸다 (appdb.iso).
--   updated_at             : 행을 UPDATE 하면 트리거(trg_<테이블>_updated_at)가 현재 시각으로 바꾼다.
--                            쓰는 쪽이 updated_at 을 직접 넣으면 그 값을 그대로 둔다.
--
-- 이 파일에 없는 v1.0 테이블:
--   site           → sites/{site_id}/site.json
--   map            → sites/{site_id}/maps/{map_id}/map.json
--   map_version    → sites/{site_id}/maps/{map_id}/{version}/
--   location       → sites/{site_id}/locations.json
--   robot          → sites/{site_id}/site.json (로봇 배정)
--   job            → sites/{site_id}/jobs.json
--   event_log      → events.db events
--   alert          → events.db alerts
--   job_history    → events.db events (job.* 이벤트)

PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS user (
  user_id                INTEGER PRIMARY KEY AUTOINCREMENT,
  login_id               TEXT NOT NULL,
  password_hash          TEXT NOT NULL,
  name                   TEXT NOT NULL,
  role                   TEXT NOT NULL CHECK (role IN ('ADMIN','OPERATOR','TRAINER')),
  is_active              INTEGER NOT NULL DEFAULT 1,
  fail_count             INTEGER NOT NULL DEFAULT 0,
  locked_until           REAL NULL,
  last_login_at          REAL NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  updated_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  CONSTRAINT uq_user_login_id UNIQUE (login_id)
);

-- 논리 참조: (map_id, map_version) → map_version(map_id, version) — sites/{site_id}/maps/{map_id}/{version}/
CREATE TABLE IF NOT EXISTS roadmap_node (
  map_id                 TEXT NOT NULL,
  map_version            TEXT NOT NULL,
  node_id                TEXT NOT NULL,
  x                      REAL NOT NULL,
  y                      REAL NOT NULL,
  node_type              TEXT NOT NULL CHECK (node_type IN ('JUNCTION','ENTRY','WORK','CHARGER','PARKING','PASS')),
  is_dead_end            INTEGER NOT NULL DEFAULT 0,
  capacity               INTEGER NOT NULL DEFAULT 1,
  source                 TEXT NOT NULL CHECK (source IN ('AUTO','MANUAL')),
  PRIMARY KEY (map_id, map_version, node_id)
);

CREATE TABLE IF NOT EXISTS roadmap_edge (
  map_id                 TEXT NOT NULL,
  map_version            TEXT NOT NULL,
  edge_id                TEXT NOT NULL,
  from_node              TEXT NOT NULL,
  to_node                TEXT NOT NULL,
  length                 REAL NOT NULL,
  width                  REAL NOT NULL,
  direction              TEXT NOT NULL CHECK (direction IN ('BIDIRECTIONAL','ONEWAY')),
  single_occupancy       INTEGER NOT NULL DEFAULT 0,
  speed_limit            REAL NULL,
  source                 TEXT NOT NULL CHECK (source IN ('AUTO','MANUAL')),
  PRIMARY KEY (map_id, map_version, edge_id),
  CONSTRAINT fk_edge_from FOREIGN KEY (map_id, map_version, from_node) REFERENCES roadmap_node(map_id, map_version, node_id) ON DELETE CASCADE,
  CONSTRAINT fk_edge_to FOREIGN KEY (map_id, map_version, to_node) REFERENCES roadmap_node(map_id, map_version, node_id) ON DELETE CASCADE
);

-- 논리 참조: (map_id) → map(map_id) — sites/{site_id}/maps/{map_id}/map.json
-- FR-A-08: 그래프 적용 설정·생성 차체 폭·목적지 매핑. 노드/엣지 컬럼 계약은 유지한다.
CREATE TABLE IF NOT EXISTS roadmap_metadata (
  map_id                 TEXT NOT NULL,
  map_version            TEXT NOT NULL,
  payload                TEXT NOT NULL,
  PRIMARY KEY (map_id, map_version)
);

-- 논리 참조: (map_id) → map(map_id) — sites/{site_id}/maps/{map_id}/map.json
CREATE TABLE IF NOT EXISTS experiment_scenario (
  scenario_id            INTEGER PRIMARY KEY AUTOINCREMENT,
  name                   TEXT NOT NULL,
  map_id                 TEXT NOT NULL,
  cond                   TEXT NOT NULL CHECK (cond IN ('1','2','3','4','5','DATA','TUNE')),
  robot_count            INTEGER NOT NULL,
  duration_sec           INTEGER NOT NULL,
  seeds                  TEXT NOT NULL,
  yaml_text              TEXT NOT NULL,
  yaml_sha256            CHAR(64) NOT NULL,
  created_by             INTEGER NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  updated_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  CONSTRAINT uq_experiment_scenario_name UNIQUE (name),
  CONSTRAINT fk_experiment_scenario_created_by FOREIGN KEY (created_by) REFERENCES user(user_id)
);

CREATE TABLE IF NOT EXISTS experiment_run (
  run_id                 TEXT NOT NULL,
  scenario_id            INTEGER NOT NULL,
  seed                   INTEGER NOT NULL,
  status                 TEXT NOT NULL CHECK (status IN ('RUNNING','STOP_REQUESTED','DONE','FAILED','INVALID')),
  host                   TEXT NOT NULL,
  progress               REAL NOT NULL DEFAULT 0,
  cpu_max                REAL NULL,
  commits                TEXT NOT NULL,
  log_prefix             TEXT NULL,
  started_at             REAL NULL,
  finished_at            REAL NULL,
  PRIMARY KEY (run_id),
  CONSTRAINT fk_experiment_run_scenario_id FOREIGN KEY (scenario_id) REFERENCES experiment_scenario(scenario_id)
);
CREATE INDEX IF NOT EXISTS idx_experiment_run_status ON experiment_run (status);

CREATE TABLE IF NOT EXISTS experiment_metric (
  run_id                 TEXT NOT NULL,
  metric_key             TEXT NOT NULL,
  value                  REAL NOT NULL,
  PRIMARY KEY (run_id, metric_key),
  CONSTRAINT fk_experiment_metric_run_id FOREIGN KEY (run_id) REFERENCES experiment_run(run_id)
);

CREATE TABLE IF NOT EXISTS tuning_study (
  study_id               INTEGER PRIMARY KEY AUTOINCREMENT,
  scenario_id            INTEGER NOT NULL,
  search_space           TEXT NOT NULL,
  n_trials               INTEGER NOT NULL,
  objective              TEXT NOT NULL,
  status                 TEXT NOT NULL DEFAULT 'QUEUED' CHECK (status IN ('QUEUED','RUNNING','DONE','FAILED')),
  trials                 TEXT NULL,
  best_params            TEXT NULL,
  validation             TEXT NULL,
  applied_config_id      INTEGER NULL,
  created_by             INTEGER NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  updated_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  CONSTRAINT fk_tuning_study_scenario_id FOREIGN KEY (scenario_id) REFERENCES experiment_scenario(scenario_id),
  CONSTRAINT fk_tuning_study_created_by FOREIGN KEY (created_by) REFERENCES user(user_id)
);
CREATE INDEX IF NOT EXISTS idx_tuning_study_status ON tuning_study (status);

CREATE TABLE IF NOT EXISTS item (
  item_id                INTEGER PRIMARY KEY AUTOINCREMENT,
  item_code              TEXT NOT NULL,
  name                   TEXT NOT NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  updated_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  CONSTRAINT uq_item_item_code UNIQUE (item_code)
);

-- 논리 참조: (map_id) → map(map_id) — sites/{site_id}/maps/{map_id}/map.json
-- 논리 참조: (site_id, station_location_id) → location 이름 — sites/{site_id}/locations.json
CREATE TABLE IF NOT EXISTS mission (
  mission_id             INTEGER PRIMARY KEY AUTOINCREMENT,
  site_id                TEXT NOT NULL,
  map_id                 TEXT NOT NULL,
  mission_type           TEXT NOT NULL CHECK (mission_type IN ('SUPPLY','RETRIEVE','RETURN','EXCHANGE')),
  item_id                INTEGER NULL,
  station_location_id    TEXT NOT NULL,
  priority               INTEGER NOT NULL DEFAULT 3,
  due_at                 REAL NULL,
  status                 TEXT NOT NULL CHECK (status IN ('PENDING','IN_PROGRESS','ON_HOLD','COMPLETED','FAILED','CANCELED')),
  pending_reason         TEXT NULL CHECK (pending_reason IN ('NO_STOCK','NO_FREE_SLOT')),
  picks                  TEXT NULL,
  requested_by           INTEGER NULL,
  run_id                 TEXT NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  started_at             REAL NULL,
  finished_at            REAL NULL,
  CONSTRAINT fk_mission_item_id FOREIGN KEY (item_id) REFERENCES item(item_id),
  CONSTRAINT fk_mission_requested_by FOREIGN KEY (requested_by) REFERENCES user(user_id),
  CONSTRAINT fk_mission_run_id FOREIGN KEY (run_id) REFERENCES experiment_run(run_id)
);
CREATE INDEX IF NOT EXISTS idx_mission_status ON mission (status);
CREATE INDEX IF NOT EXISTS idx_mission_queue ON mission (status, priority, created_at);

-- 논리 참조: (site_id, location_id) → location 이름 — sites/{site_id}/locations.json
-- 논리 참조: (robot_id) → robot(robot_id) — sites/{site_id}/site.json (로봇 배정)
CREATE TABLE IF NOT EXISTS container (
  container_id           TEXT NOT NULL,
  site_id                TEXT NOT NULL,
  item_id                INTEGER NULL,
  qty                    INTEGER NOT NULL DEFAULT 0,
  status                 TEXT NOT NULL CHECK (status IN ('STORED','IN_TRANSIT','AT_STATION','EMPTY','HOLD')),
  location_id            TEXT NULL,
  robot_id               TEXT NULL,
  reserved_mission_id    INTEGER NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  updated_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  PRIMARY KEY (container_id),
  CONSTRAINT fk_container_item_id FOREIGN KEY (item_id) REFERENCES item(item_id),
  CONSTRAINT fk_container_reserved_mission_id FOREIGN KEY (reserved_mission_id) REFERENCES mission(mission_id),
  CONSTRAINT chk_container_place CHECK ((location_id IS NULL) <> (robot_id IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_container_status ON container (status);

-- 미사용 (머리말 참고): 선후관계 원본은 sites/{site_id}/jobs.json 의 depends_on 이다. 설계서 스키마라 남겨 둔다.
-- 논리 참조: (job_id) → job(job_id) — sites/{site_id}/jobs.json
-- 논리 참조: (pre_job_id) → job(job_id) — sites/{site_id}/jobs.json
CREATE TABLE IF NOT EXISTS job_dependency (
  job_id                 TEXT NOT NULL,
  pre_job_id             TEXT NOT NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  PRIMARY KEY (job_id, pre_job_id),
  CONSTRAINT chk_dep_self CHECK (job_id <> pre_job_id)
);

-- 미션이 잡은 빈 슬롯 (FR-S-18). 설계서는 location.reserved_mission_id 이나 location 은 JSON 저장소라 여기에 둔다.
-- PRIMARY KEY 가 잠금이다: 이미 있는 행에 INSERT 하면 실패하므로 두 미션이 같은 슬롯을 잡지 못한다.
CREATE TABLE IF NOT EXISTS slot_lock (
  site_id                TEXT NOT NULL,
  location_id            TEXT NOT NULL,
  mission_id             INTEGER NOT NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  PRIMARY KEY (site_id, location_id),
  CONSTRAINT fk_slot_lock_mission_id FOREIGN KEY (mission_id) REFERENCES mission(mission_id)
);
CREATE INDEX IF NOT EXISTS idx_slot_lock_mission ON slot_lock (mission_id);

-- 미션 → 작업 (FR-S-18). 설계서는 job.mission_id 이나 작업은 JSON 저장소(jobs.json)라 여기에 둔다. seq 는 템플릿 순서.
CREATE TABLE IF NOT EXISTS mission_job (
  mission_id             INTEGER NOT NULL,
  job_id                 TEXT NOT NULL,
  seq                    INTEGER NOT NULL,
  container_id           TEXT NULL,
  PRIMARY KEY (job_id),
  CONSTRAINT fk_mission_job_mission_id FOREIGN KEY (mission_id) REFERENCES mission(mission_id)
);
CREATE INDEX IF NOT EXISTS idx_mission_job_mission ON mission_job (mission_id, seq);

-- 논리 참조: (job_id) → job(job_id) — sites/{site_id}/jobs.json
CREATE TABLE IF NOT EXISTS inventory_log (
  log_id                 INTEGER PRIMARY KEY AUTOINCREMENT,
  container_id           TEXT NOT NULL,
  event                  TEXT NOT NULL CHECK (event IN ('REGISTER','PICK','DROP','ADJUST','LOCK','UNLOCK')),
  from_place             TEXT NULL,
  to_place               TEXT NULL,
  job_id                 TEXT NULL,
  user_id                INTEGER NULL,
  reason                 TEXT NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  CONSTRAINT fk_inventory_log_container_id FOREIGN KEY (container_id) REFERENCES container(container_id),
  CONSTRAINT fk_inventory_log_user_id FOREIGN KEY (user_id) REFERENCES user(user_id)
);
CREATE INDEX IF NOT EXISTS idx_inv_container ON inventory_log (container_id, created_at);

-- 논리 참조: (job_id) → job(job_id) — sites/{site_id}/jobs.json
CREATE TABLE IF NOT EXISTS assignment_log (
  assign_log_id          INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id                 TEXT NOT NULL,
  robot_id               TEXT NOT NULL,
  strategy               TEXT NOT NULL CHECK (strategy IN ('GREEDY','COST','OPT')),
  trigger_kind           TEXT NOT NULL CHECK (trigger_kind IN ('ASSIGN','REASSIGN_URGENT','REASSIGN_FAULT','REASSIGN_OPT','REASSIGN_ETA')),
  terms                  TEXT NOT NULL,
  total                  REAL NOT NULL,
  rank_no                INTEGER NOT NULL,
  chosen                 INTEGER NOT NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0)
);
CREATE INDEX IF NOT EXISTS idx_assign_job ON assignment_log (job_id, created_at);

-- 논리 참조: (job_id) → job(job_id) — sites/{site_id}/jobs.json
CREATE TABLE IF NOT EXISTS order_log (
  order_log_id           INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id               TEXT NOT NULL,
  order_update_id        INTEGER NOT NULL,
  job_id                 TEXT NULL,
  robot_id               TEXT NOT NULL,
  node_count             INTEGER NOT NULL,
  released_count         INTEGER NOT NULL,
  reason                 TEXT NOT NULL CHECK (reason IN ('NEW','EXTEND','REPLAN','DETOUR','CANCEL')),
  payload                TEXT NOT NULL,
  sent_at                REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_log_order_id ON order_log (order_id);

-- 논리 참조: (site_id) → site(site_id) — sites/{site_id}/site.json
CREATE TABLE IF NOT EXISTS strategy_config (
  config_id              INTEGER PRIMARY KEY AUTOINCREMENT,
  site_id                TEXT NOT NULL,
  allocator              TEXT NOT NULL CHECK (allocator IN ('GREEDY','COST','OPT')),
  w_travel               REAL NOT NULL DEFAULT 1.0,
  w_wait                 REAL NOT NULL DEFAULT 0.5,
  w_battery              REAL NOT NULL DEFAULT 0.8,
  w_congestion           REAL NOT NULL DEFAULT 0.6,
  w_due                  REAL NOT NULL DEFAULT 1.2,
  integrated_cost        INTEGER NOT NULL DEFAULT 1,
  topk                   INTEGER NOT NULL DEFAULT 5,
  dry_run_budget_ms      INTEGER NOT NULL DEFAULT 300,
  preassign              INTEGER NOT NULL DEFAULT 1,
  reassign_threshold_pct REAL NOT NULL DEFAULT 10,
  reassign_max           INTEGER NOT NULL DEFAULT 2,
  reassign_lock_sec      REAL NOT NULL DEFAULT 2,
  opt_period_sec         REAL NOT NULL DEFAULT 5,
  opt_limit_sec          REAL NOT NULL DEFAULT 1,
  default_max_inbound    INTEGER NOT NULL DEFAULT 2,
  on_predecessor_failed  TEXT NOT NULL DEFAULT 'HOLD' CHECK (on_predecessor_failed IN ('HOLD','CASCADE_CANCEL')),
  pending_retry_sec      INTEGER NOT NULL DEFAULT 10,
  source                 TEXT NULL,
  use_ai_congestion      INTEGER NOT NULL DEFAULT 0,
  congestion_lambda      REAL NOT NULL DEFAULT 0.8,
  exclude_anomaly_robots INTEGER NOT NULL DEFAULT 0,
  traffic_control        TEXT NOT NULL DEFAULT 'ZONE' CHECK (traffic_control IN ('NONE','ZONE','RESERVATION')),
  lookahead_nodes        INTEGER NOT NULL DEFAULT 3,
  safety_margin_sec      REAL NOT NULL DEFAULT 0.5,
  deadlock_check_sec     INTEGER NOT NULL DEFAULT 1,
  deadlock_alert_sec     INTEGER NOT NULL DEFAULT 30,
  use_ai_battery         INTEGER NOT NULL DEFAULT 0,
  charge_threshold_pct   REAL NOT NULL DEFAULT 25,
  charge_done_pct        REAL NOT NULL DEFAULT 90,
  min_remaining_min      REAL NOT NULL DEFAULT 15,
  is_active              INTEGER NOT NULL,
  updated_by             INTEGER NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  CONSTRAINT fk_strategy_config_updated_by FOREIGN KEY (updated_by) REFERENCES user(user_id)
);
CREATE INDEX IF NOT EXISTS idx_cfg_active ON strategy_config (site_id, is_active);

CREATE TABLE IF NOT EXISTS ai_dataset (
  dataset_id             TEXT NOT NULL,
  module                 TEXT NOT NULL CHECK (module IN ('AI1_CONGESTION','AI2_BATTERY','AI3_ANOMALY')),
  map_id                 TEXT NULL,
  status                 TEXT NOT NULL DEFAULT 'READY' CHECK (status IN ('READY','DEPRECATED')),
  source                 TEXT NOT NULL,
  source_run_ids         TEXT NULL,
  split_seed             INTEGER NOT NULL,
  splits                 TEXT NULL,
  samples                TEXT NULL,
  features               TEXT NULL,
  gcs_uri                TEXT NOT NULL,
  sha256                 CHAR(64) NOT NULL,
  created_by             INTEGER NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  PRIMARY KEY (dataset_id),
  CONSTRAINT fk_ai_dataset_created_by FOREIGN KEY (created_by) REFERENCES user(user_id)
);

CREATE TABLE IF NOT EXISTS ai_training_run (
  train_id               INTEGER PRIMARY KEY AUTOINCREMENT,
  module                 TEXT NOT NULL CHECK (module IN ('AI1_CONGESTION','AI2_BATTERY','AI3_ANOMALY')),
  dataset_id             TEXT NOT NULL,
  script                 TEXT NOT NULL,
  status                 TEXT NOT NULL DEFAULT 'RUNNING' CHECK (status IN ('RUNNING','SUCCEEDED','FAILED','STALE')),
  hyperparams            TEXT NOT NULL,
  runtime                TEXT NULL,
  progress               TEXT NULL,
  best_val_loss          REAL NULL,
  test_metrics           TEXT NULL,
  curve_uri              TEXT NULL,
  random_seed            INTEGER NOT NULL,
  error                  TEXT NULL,
  last_report_at         REAL NOT NULL,
  started_by             INTEGER NULL,
  started_at             REAL NOT NULL,
  finished_at            REAL NULL,
  CONSTRAINT fk_ai_training_run_dataset_id FOREIGN KEY (dataset_id) REFERENCES ai_dataset(dataset_id),
  CONSTRAINT fk_ai_training_run_started_by FOREIGN KEY (started_by) REFERENCES user(user_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_training_run_module ON ai_training_run (module);
CREATE INDEX IF NOT EXISTS idx_ai_training_run_status ON ai_training_run (status);
CREATE INDEX IF NOT EXISTS idx_tr_status ON ai_training_run (status, last_report_at);

CREATE TABLE IF NOT EXISTS ai_model (
  model_id               INTEGER PRIMARY KEY AUTOINCREMENT,
  module                 TEXT NOT NULL CHECK (module IN ('AI1_CONGESTION','AI2_BATTERY','AI3_ANOMALY')),
  map_id                 TEXT NULL,
  map_version            TEXT NULL,
  version                TEXT NOT NULL,
  algorithm              TEXT NOT NULL,
  dataset_id             TEXT NOT NULL,
  train_id               INTEGER NULL,
  file_key               TEXT NOT NULL,
  model_card             TEXT NOT NULL,
  metrics                TEXT NOT NULL,
  threshold              REAL NULL,
  status                 TEXT NOT NULL DEFAULT 'REGISTERED' CHECK (status IN ('REGISTERED','ACTIVE','RETIRED')),
  created_by             INTEGER NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  activated_at           REAL NULL,
  CONSTRAINT uq_ai_model_version UNIQUE (version),
  CONSTRAINT fk_ai_model_dataset_id FOREIGN KEY (dataset_id) REFERENCES ai_dataset(dataset_id),
  CONSTRAINT fk_ai_model_train_id FOREIGN KEY (train_id) REFERENCES ai_training_run(train_id),
  CONSTRAINT fk_ai_model_created_by FOREIGN KEY (created_by) REFERENCES user(user_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_model_module ON ai_model (module);
CREATE INDEX IF NOT EXISTS idx_ai_model_map_id ON ai_model (map_id);

CREATE TABLE IF NOT EXISTS ai_prediction_log (
  pred_id                INTEGER PRIMARY KEY AUTOINCREMENT,
  model_id               INTEGER NULL,
  target_type            TEXT NOT NULL CHECK (target_type IN ('NODE','ROBOT')),
  target_id              TEXT NOT NULL,
  horizon_sec            INTEGER NOT NULL,
  predicted              REAL NOT NULL,
  actual                 REAL NULL,
  is_fallback            INTEGER NOT NULL,
  run_id                 TEXT NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  CONSTRAINT fk_ai_prediction_log_model_id FOREIGN KEY (model_id) REFERENCES ai_model(model_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_prediction_log_run_id ON ai_prediction_log (run_id);
CREATE INDEX IF NOT EXISTS idx_pl_target ON ai_prediction_log (target_type, target_id, created_at);

CREATE TABLE IF NOT EXISTS copilot_log (
  log_id                 INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id                INTEGER NOT NULL,
  question               TEXT NOT NULL,
  tool_calls             TEXT NOT NULL,
  answer                 TEXT NULL,
  evidence               TEXT NULL,
  latency_ms             INTEGER NULL,
  error                  TEXT NULL,
  created_at             REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0),
  CONSTRAINT fk_copilot_log_user_id FOREIGN KEY (user_id) REFERENCES user(user_id)
);

-- updated_at 자동 갱신 (UPDATE 문이 updated_at 을 바꾸지 않았을 때만. recursive_triggers 가 꺼져 있어 다시 불리지 않는다)
CREATE TRIGGER IF NOT EXISTS trg_user_updated_at AFTER UPDATE ON "user"
FOR EACH ROW WHEN NEW.updated_at IS OLD.updated_at
BEGIN
  UPDATE "user" SET updated_at = ((julianday('now') - 2440587.5) * 86400.0) WHERE rowid = NEW.rowid;
END;
CREATE TRIGGER IF NOT EXISTS trg_experiment_scenario_updated_at AFTER UPDATE ON experiment_scenario
FOR EACH ROW WHEN NEW.updated_at IS OLD.updated_at
BEGIN
  UPDATE experiment_scenario SET updated_at = ((julianday('now') - 2440587.5) * 86400.0) WHERE rowid = NEW.rowid;
END;
CREATE TRIGGER IF NOT EXISTS trg_tuning_study_updated_at AFTER UPDATE ON tuning_study
FOR EACH ROW WHEN NEW.updated_at IS OLD.updated_at
BEGIN
  UPDATE tuning_study SET updated_at = ((julianday('now') - 2440587.5) * 86400.0) WHERE rowid = NEW.rowid;
END;
CREATE TRIGGER IF NOT EXISTS trg_item_updated_at AFTER UPDATE ON item
FOR EACH ROW WHEN NEW.updated_at IS OLD.updated_at
BEGIN
  UPDATE item SET updated_at = ((julianday('now') - 2440587.5) * 86400.0) WHERE rowid = NEW.rowid;
END;
CREATE TRIGGER IF NOT EXISTS trg_container_updated_at AFTER UPDATE ON container
FOR EACH ROW WHEN NEW.updated_at IS OLD.updated_at
BEGIN
  UPDATE container SET updated_at = ((julianday('now') - 2440587.5) * 86400.0) WHERE rowid = NEW.rowid;
END;
