# 개발 구조와 구현 규칙

[프로젝트 시작 안내](../README.md) · [에이전트 작업 규칙](../CLAUDE.md) · [운영 제어와 관측](operations.md) · [충전과 대기 위치](charging.md) · [AI 학습·운영](ai.md) · [AI 데이터 정제](ai-dataset.md) · [로드맵](roadmap.md)

구현의 세부 규칙을 모은 문서다. 설치·실행은 README, 서버 사용/API는 FMS README에서 관리한다.
기존 설계의 검증 수치와 성능 값은 개발 당시의 관측 참고값이며 환경에 따라 달라진다.

## 구성 요소와 통신

| 구성 요소 | 책임 | 통신 |
|---|---|---|
| C++ 로봇 클라이언트 | 로봇별 오더 실행·경로계획·물리·위치 추정 | MQTT 상태/오더, HTTP 맵 다운로드 |
| FMS | 현장·맵·목적지·작업·승강기 관리, 자동 배정 | REST/WebSocket, 로봇·승강기 MQTT |
| Qt 뷰어 | 관측과 표시, 로봇을 따라 맵 전환 | MQTT 구독과 FMS HTTP GET |
| Mosquitto | 메시지 중계 | 개발 기본 localhost:1883 |

`common/schemas.py`는 로봇 메시지, `common/map_model.py`는 맵,
`common/map_annotations.py`는 주석, `common/elevator_proto.py`는 승강기 MQTT 계약의 원본이다.
FMS는 이 리포의 common을 직접 사용한다. 로봇·뷰어는 별도 AMR-simulator 리포에 있고, 그쪽 `viewer/common`은 사본, C++ 계약은 수동 포팅한다.


## FMS와 웹 UI

관리 화면의 현장·맵 표시와 작업 대상 선택은 [웹 UI 사용 순서](../fms_server/README.md#웹-ui-사용-순서)를 참고한다.

- `main.py`의 lifespan이 저장소·MQTT·맵 코디네이터·작업 코디네이터·승강기 제어기·내장 시뮬레이터·배정 루프를 시작하고 종료한다.
- `task.py`는 작업 상태와 단일 층 Order, 다층 stage 실행을 담당한다. `route.py`가 층간 계획을 만들고 `elevator_ctl.py`가 수신 상태와 임대를 관리한다.
- `allocator.py`는 게시판 작업을 1초마다 확인한다. 수동·자동 배정과 상태 갱신은 작업 코디네이터의 같은 락을 사용한다.
- 지도 버전 저장은 `mapkit/store.py`, 읽기·검증은 `ingest.py`, 주행금지구역 굽기는 `bake.py`가 담당한다. 수정 시 이전 baked 이미지가 아니라 source를 재사용한다.
- `locations.py`의 공유 RLock과 임시 파일 교체가 요청 간 쓰기를 보호한다. 목적지 이름 변경은 프리셋과 미해결 수동 pending 작업의 참조를 갱신하며, 이미 생성된 작업 스냅샷은 유지한다.
- 픽업스테이션(`pickup_stations.py`, `api/pickup_stations.py`)은 맵 버전의 pickup zone과 `locations.json`의 `type=pickup` location을 `zone_id`로 1:1 연결한다.
  락 순서는 `JobCoordinator.lock → _EDIT_LOCK → LocationStore._lock`이다. 생성·zone 변경은 `edit_zone(activate=False)`로 새 버전을 준비하고
  location을 쓴 뒤 활성화한다. 두 파일은 원자적이지 않으므로 목록 조회가 양쪽을 대조해 broken을 표시하고 삭제로 정리한다.
  pickup zone은 `prohibit_zones()`에 들지 않아 굽지 않는다.
- 웹 UI의 React 소스는 `frontend/`에서 Vite로 빌드하고 FastAPI가 `/react/`에서 제공한다. `/`는 `/react/`로 넘긴다. 옛 관제 UI의 HTML/CSS/JS는 `fms_server/static/`에 있고 `/legacy`에서 제공한다(React 빌드가 없으면 `/`에서도). 옛 UI의 `fms.js`는 현장·맵 선택과 Canvas, `zone-editor.js`/`map-points.js`는 배치 편집, `jobs.js`는 프리셋과 게시판을 맡는다. 메뉴 분류와 여닫기 방식은 [웹 UI 사용 순서](../fms_server/README.md#웹-ui-사용-순서)를 따른다.
- `robot-details.js`는 DOM을 유지하며 팝업 데이터를 갱신한다. `elevator-status.js`는 운행 상태 표만 갱신해 연결 편집 폼을 보존한다. 서버 미연결, 상태 미수신, 오래된 마지막 수신값을 구분한다.

## 이벤트 로그와 그 위의 기능

- `events.py` 의 `EventLog` 가 `events.db`(sqlite3, WAL)에 이력을 쌓는다. `record()` 는 큐에 넣기만 하므로 paho 스레드·코디네이터 락 안에서 불러도 된다. `event-log` 워커가 묶어서 commit 하고 그 뒤에 구독자를 부른다.
- 현재 상태의 원본은 여전히 JSON 파일이다. `events.db` 에는 쌓이는 것만 둔다 (이벤트, 알림, webhook 대기열 — 같은 연결과 `db_lock` 을 공유한다).
- `robot_events.py` 는 `Fleet` 리스너로 State 의 **변화만** 남기고, 상태별 체류 시간과 주행 거리를 1분마다 `robot.usage` 로 저장한다.
- `kpi.py` 는 이벤트를 읽어 집계만 한다 (상태 저장 없음). `alerts.py` 는 배정 루프에서 상태 규칙을 평가하고 이벤트 구독으로 사건 규칙을 받는다. `webhooks.py` 는 이벤트 구독에서 대기열에 넣고 `webhooks` 워커가 보낸다.
- `api/observe.py` 의 `EventStream` 은 워커 스레드의 이벤트를 `call_soon_threadsafe` 로 asyncio 루프에 넘겨 WebSocket 으로 흘린다.
- `auth.py` 의 `authorize` 는 모든 API 라우터의 의존성이다. 일반 API는 `FMS_AUTH=0`이면 바로 통과하지만, 계정 관리(`/api/v1/users`)는 인증이 꺼져 있으면 503으로 막는다. 인증을 켜면 계정 관리와 키·webhook·현장 삭제는 admin API 키만 허용한다.

## 업무 DB (`fms.db`)

- 팀 결정(MySQL 미사용)에 따라 새 데이터(사용자·미션·재고·예약·로드맵·실험·AI 기록)는 `appdb.py` 의 `AppDb` 가 여는 `{FMS_DATA_ROOT}/fms.db`(sqlite3, WAL)에 둔다. 기존 JSON 파일과 `events.db` 는 그대로다.
- 스키마 원본은 `fms_server/sql/Data.sql`(산출물 Data.sql, 23개 테이블)이다. 서버가 시작할 때마다 이 파일을 실행한다 (`IF NOT EXISTS`). 버전은 `PRAGMA user_version` 에 적고, 서버보다 새 버전 파일이면 시작하지 않는다.
- 시각 컬럼(`*_at`, `locked_until`)은 모두 UTC Unix epoch 초(REAL)다. `events.db` 의 `ts` 와 같은 단위라 이벤트와 실험·AI 기록을 변환 없이 시간으로 엮는다. 코드에서 넣을 때는 `appdb.now()` 를 쓴다. REST 응답의 `*_at` 은 기존 API(jobs·locations)처럼 ISO 8601 UTC 문자열로 바꿔 내보낸다 (`appdb.iso()`). DB 는 epoch, API 는 ISO 다. `updated_at` 은 UPDATE 때 트리거가 갱신한다 (직접 넣은 값은 그대로 둔다).
- 스키마를 바꿔 기존 파일 변환이 필요하면 `SCHEMA_VERSION` 을 올리고 `_open` 에 변환 단계를 더한다. v1(#119, 시각 TEXT) → v2 는 `_migrate_v1` 이 데이터를 보존하며 바꾼다.
- `user` 계정 CRUD는 `users.py`와 `api/users.py`가 담당한다. 첫 활성 ADMIN은 인증을 켠 뒤 admin API 키로 생성하며, 스키마 시드 계정은 두지 않는다. 비밀번호는 bcrypt 해시만 저장한다.
- 보존 기간으로 지우는 `events.db` 와 섞지 않으려고 파일을 나눴다. 연결은 하나를 RLock 으로 나눠 쓴다 (단일 프로세스·worker 1개 전제). `foreign_keys` 는 연결마다 켠다.
- lifespan 이 열어 `app.state.db` 에 싣고 종료 때 닫는다 (초기화가 중간에 실패해도 닫힌다). 쓰기는 `with db.transaction() as c:` 로 하고 예외가 나면 전부 되돌린다. 읽기는 `db.query(sql, params)`.
- 로드맵 API와 작업 경로 계획도 같은 `AppDb`를 주입받는다. `roadmap_node`·`roadmap_edge`는 #119의 컬럼을 유지하고, FR-A-08의 보조 설정을 `roadmap_metadata`에 저장한다.
- JSON 쪽 식별자는 외래키 없이 논리 참조다: `job_id` 는 `"{site_id}-J0001"` 문자열, location 은 현장 안의 이름이므로 `mission`·`container` 는 `site_id` 를 함께 가진다. 설계서 초안에서 바꾼 점은 `Data.sql` 머리말에 적었다.
- 재시작 복원(NFR-06)은 `tests/test_appdb.py` 가 검사한다 (다시 열기, close 없이 종료, lifespan 재시작).

## 미션 분해 (`missions.py`)

- FR-S-18 (설계서 UC-S11 · 6.2-24 · FN-18~21). 운영자는 유형·자재·스테이션·우선순위·납기만 정하고, 꺼낼 컨테이너·놓을 슬롯·작업은 `MissionPlanner` 가 정한다. 요청·미리보기 API 는 `api/missions.py` ([API 표](../fms_server/README.md)). 경로는 location 이름이 현장마다 따로라 현장 아래(`/sites/{site}/missions`)에 두고, 스테이션은 이름으로 받으며 map_id 는 스테이션의 맵으로 정한다. lifespan 이 `app.state.missions` 에 싣는다.
- 템플릿: 공급(SUPPLY) = 보관 슬롯 PICK → 스테이션 DROP, 회수(RETRIEVE) = 스테이션 PICK → 빈 버퍼(`type=buffer`) DROP, 반환(RETURN) = 스테이션 PICK → 빈 보관 슬롯 DROP, 교체(EXCHANGE) = 회수 → 공급. 공급·교체는 자재 코드가 필요하고, 회수·반환은 스테이션에 놓인 컨테이너를 대상으로 한다.
- 스테이션 용량은 1이다. 교체는 스테이션이 비어 있으면 회수 없이 공급만 만든다. 공급인데 스테이션에 빈 박스(`EMPTY`)가 있으면 그 박스의 회수를 선행으로 붙이고, 자재가 남은 박스가 있거나 다른 미션이 스테이션을 잡았으면 `NO_FREE_SLOT` 이다. 회수가 붙으면 회수 근거를 `picks.retrieve` 에 남긴다.
- 선택 비용(초) = 이동 시간 + λ·혼잡·이동 시간 + μ·대기열. 이동 시간은 그 맵 로봇들의 평균 위치 → PICK → DROP 직선 거리 / 0.5 m/s, 혼잡은 AI-1 예측(연결 전 0), 대기열은 그 location 을 목적지로 가진 끝나지 않은 작업 수. 납기까지 300초 미만이면 이동 시간에 2배 가중을 둔다 (UC-S11 ③a, 기준은 설계서에 없어 `URGENT_SEC`·`URGENT_TRAVEL_WEIGHT` 상수). 1·2위 후보와 비용 항목, 가중값(`travel_weight`)을 `mission.picks` 에 남긴다.
- 잠금(`InventoryStore.lock`/`unlock`): 컨테이너는 `container.reserved_mission_id` 조건부 UPDATE, 빈 슬롯·대상 스테이션은 `slot_lock` 행 INSERT (PRIMARY KEY 가 잠금). 한 트랜잭션이라 하나라도 잡혀 있으면 전부 되돌린다. 충돌하면 그 후보를 빼고 다시 고른다. 잠긴 슬롯에는 컨테이너를 등록할 수 없다.
- 작업: PICK·DROP 두 명령짜리 게시판 작업을 만들고 `mission_job` 으로 미션에 연결한다. 작업 우선순위는 미션 우선순위(1~5, 클수록 먼저)를 그대로 쓴다. 선행이 있는 작업(교체·빈 박스 회수의 공급)은 `depends_on` 으로 만들어 blocked 로 두고, 회수가 success 면 pending 으로 풀린다 ([선후관계](../fms_server/README.md#선후관계-fr-s-20)).
- 후보가 없으면 미션은 PENDING(사유 `NO_STOCK`·`NO_FREE_SLOT`)으로 남고, allocator tick 이 10초마다 다시 분해한다.
- 취소(FR-U-11): `MissionPlanner.cancel` 이 미션을 먼저 CANCELED·잠금 해제로 닫고(작업 종료 리스너가 ON_HOLD 로 바꾸지 않게) 하위 작업을 후속부터 `JobCoordinator.cancel` 로 취소한다 (`missions.cancel_job`, main 이 연결). 실린 컨테이너의 정리 작업은 mission_job 에 넣지 않는다.
- 추적·미션 상태(FR-S-19): `JobCoordinator.command_listeners`·`finish_listeners` 에 `on_command_done`·`on_job_finished` 를 건다 (코디네이터 락 안, paho 스레드). 컨테이너 위치 갱신은 [재고](../fms_server/README.md#재고-자재컨테이너). 미션 작업이 모두 success 면 COMPLETED, 실패·취소면 선행 실패 정책에 따라 ON_HOLD(`mission_on_hold` 알림, 잠금 유지) 또는 FAILED. COMPLETED·FAILED 는 상태 변경과 잠금 해제를 한 트랜잭션으로 한다. 재시도한 작업은 `retry_of` 를 따라 원래 미션 작업 자리로 본다.
- 락 순서: `JobCoordinator.lock` 안에서 location 목록을 먼저 읽고, DB 트랜잭션 안에서는 다른 락을 잡지 않는다. 작업 생성은 DB 트랜잭션 밖에서 하고, 실패하면 잠금을 푼다.

## AI 데이터 정제

- `ai/dataset.py`는 운행 폴더의 이벤트와 State를 특징 생성 전에 정제한다.
- 무효 운행·워밍업·맵 밖 좌표·`header_id` 역행을 제외하고, 결측이나 형식 오류 행은 이유와 함께 별도로 보존한다.
- 입력 계약과 호출 예시는 [AI 데이터 정제](ai-dataset.md)에서 관리한다.
- `ai_adapter.py`는 모델 부재·예외·NaN·시간 초과 시 규칙값을 반환한다. 시간 초과 뒤 60초 동안 해당 종류의 차단기를 열고, 같은 대체 이유 이벤트는 분당 한 번만 기록한다.
- `ai/checkpoint.py`와 `deploy/ai/`는 Spot VM 학습의 epoch 재개, 체크포인트 해시 검증, 결과 동기화와 정상 완료 후 자동 종료를 담당한다.
- `training.py`는 공유 `AppDb`의 `ai_training_run` 테이블에 학습 시작·epoch 진행·선점 재개·완료를 기록한다. REST 경로는 `/api/v1/ai/training-runs`이며 스키마 원본은 `fms_server/sql/Data.sql`이다.
- `model_registry.py`는 `models/{kind}/{name}/model_card.json`을 등록하고 채택 모델만 활성화하며 `active.json` 이력으로 롤백한다. `dataset_catalog.py`는 `datasets/{version}/manifest.json`의 운행·seed·샘플·특징 정보를 조회한다.
- 학습·평가·ONNX 변환·운영 반영 절차는 [AI 학습·평가·운영 추론](ai.md)에서 관리한다.

## 운영 제어와 자동화

- 새 주기 로직은 스레드를 만들지 않고 `allocator.py` 1초 루프의 tick 목록에 얹는다: 로봇 이벤트, 교통 안전(`task.tick_safety`), 배터리·대기 복귀(`battery.py`), 예약 실행(`scheduler.py`), 알림.
- 현장 정지·대피 상태는 `site.json` 의 `ops` 에 있다 (`sites.py` `paused_for`/`evacuating`/`allocation_blocked`). `coordinator.py` 가 나중에 접속한 로봇에도 `PAUSE` 를 보낸다. 정지·대피는 교통 예약·승강기 임대를 풀지 않는다.
- 배정은 `assign.py` 의 `rank_candidates` 로 후보 순서를 정하고 `dispatch` 가 가용성을 다시 검사한다. `route_cost.py` 의 맵별 정책이 켜지면 예상 대기를 거리 비용으로 환산해 후보·통로 순서에만 더하고, 예약·진입 허가 규칙은 그대로다.
- 할당 전략 (FR-S-04): 현장 `strategy_config.allocator` (`StrategyConfig.allocation`, 행이 없으면 GREEDY). 변경은 `PUT /sites/{site}/config/strategy` (FR-A-12, [README](../fms_server/README.md)).
  - GREEDY (기본): 위 `rank_candidates` 순서 그대로 (거리 + 승강기 + 배터리).
  - COST: `assign.cost_rank` 가 같은 후보를 5항 가중합으로 다시 줄 세운다. 이동 시간 = (거리 + 승강기 환산) / 0.5 m/s, 대기 = 같은 목적지로 먼저 가는 진행 중 작업 수 × 30 초 + AI 대기 가산, 배터리 = 100 − 충전량, 혼잡 = 목적지 3 m 안 다른 로봇 수 × 10 초, 납기 = 도착 예상이 마감을 넘는 초. 가중치는 `w_travel`·`w_wait`·`w_battery`·`w_congestion`·`w_due` (기본 1.0·0.5·0.8·0.6·1.2). AI 대기 가산은 정책 `use_ai_congestion` 이 켜졌을 때만 `congestion_lambda` 배로 더하고, 순위는 상위 `topk` 대까지만 시도한다.
  - 통합 비용 (FR-S-22, 설계서 FN-22·그림 6.12 7~8단계, `JobCoordinator._integrated_rank`): COST·OPT 이고 정책 `integrated_cost` 가 켜져 있으며 작업 맵이 RESERVATION 이면, 1차 비용 상위 `topk`(기본 5) 후보만 오더를 시험 준비해 `ReservationTable.dry_reserve`(예약 테이블을 바꾸지 않음)로 출발 대기를 구하고 대기 + 이동 예상(도착 시각) 순으로 다시 줄 세운다. 현장마다 배정 주기당 `dry_run_budget_ms`(기본 300ms)를 넘으면 남은 후보는 1차 비용 순서 그대로 뒤에 둔다. 배정 근거 terms 에 `dry_wait_s`·`arrival_s`. ZONE 맵·다층 작업은 1차 비용 그대로. AI 후보 특징 계산의 시험 오더도 같은 dry 준비를 써서 예약 테이블에 남지 않는다.
  - OPT (FR-S-23, 설계서 6.2-27, `allocator_opt.py`): 비어 있는 로봇에 작업마다 고를 때는 COST 와 같다. `preassign` 이 켜져 있으면 사전 배정·재배치 주기(`opt_period_sec`, 우선순위 5 작업이 새로 오면 바로)에 아래 COST 사전 배정·재배치 대신 OR-Tools CP-SAT 으로 PENDING 작업과 바꿀 수 있는 planned 작업(잠금·횟수 초과·지정 로봇 제외), 작업 중·비어 있는 로봇의 배정·순서를 `opt_limit_sec`(기본 1초) 안에 푼다. 입력: 로봇의 출발점·시각(작업 중이면 지금 작업의 마지막 목적지와 남은 거리 ÷ 0.5 m/s), 작업 첫 목적지까지·작업 사이 이동 시간과 작업 안 이동 시간(같은 맵 직선 근사, 층을 넘는 계획 없음), 납기. 목적 = Σ 완료 시각 + 5 × Σ 납기 지연 + 못 맡긴 작업당 3600초. 작업 30건, 로봇당 3건, 로봇마다 가까운 작업 8건까지만 둔다. 결과는 로봇마다 순서의 첫 작업만 반영한다 (비어 있으면 바로 오더, 작업 중이면 planned, 로봇당 1건). planned 를 다른 로봇으로 옮기는 것은 예상 완료 시각이 `reassign_threshold_pct` 이상 줄고 `reassign_count < reassign_max` 일 때만이다. 배정 근거 전략 `OPT`, terms 에 예상 완료·지연·목적값(`objective`)·최적 여부. 시간 안에 해가 없거나 ortools 가 없으면 그 주기는 COST 사전 배정·재배치로 계산한다. ortools 는 선택 의존성이다 (`.venv/bin/pip install -r requirements-opt.txt`). 입력은 배정 루프의 코디네이터 락 안에서 모으고, 풀이는 락 밖에서 한 뒤 락을 다시 잡아 그때 작업 상태로 반영한다 (풀이 중 바뀐 작업이 있으면 그 결과는 버리고 다음 주기에 다시 푼다). 그래서 풀이 동안 API·State 처리가 기다리지 않는다.
  - 사전 배정·재배치 (FR-S-21, 설계서 UC-S13): COST·OPT 이고 `preassign` 일 때만. 배정 루프 뒤 남은 pending 작업을 작업 중이고 planned 가 없는 로봇에 `planned` 로 정한다 (비용 = 그 로봇의 남은 경로 + 앞 작업 끝에서 새 목적지까지 직선 거리로 낸 COST 5항, 같은 맵만). 루프 시작 때 비어진 planned 로봇에 먼저 오더를 보낸다. 이때도 일반 배정과 같이 대피·현장/맵 정지와 동시 접근 상한(FR-S-24)을 다시 보고, 걸리면 planned 로 둔 채 이유(`error`)만 남기고 기다린다. `opt_period_sec`(우선순위 5 작업이 새로 오면 바로)마다 planned 를 다시 계산해 비용이 `reassign_threshold_pct` 이상 줄고 `reassign_count < reassign_max` 이면 바꾼다. 비어 있는 로봇이 더 싸면 pending 으로 풀어 그 로봇에 바로 배정한다. 남은 거리가 `reassign_lock_sec` × 0.5 m/s 이하면(곧 오더 발행) 바꾸지 않는다. planned 로봇이 끊기거나 점검·장애 격리되면 pending 으로 돌린다 (횟수 안 셈). 배정 근거는 계기 `ASSIGN`(사전 배정)·`REASSIGN_OPT`/`REASSIGN_URGENT`(재배치), 이벤트 `job.planned`·`job.replanned`·`job.plan_released`.
  - 동시 접근 상한(`default_max_inbound`·location `max_inbound`)에 닿은 location 으로 가는 작업은 후보에서 뺀다 (`job.error` 에 이유, 전략과 상관없이, [FR-S-24](traffic.md#location-대기-지점동시-접근-제한-fr-s-24)). 선행 작업이 남은 작업은 원래 `blocked` 라 게시판에 오르지 않는다.
- 운영 규칙 (FR-A-23): `strategy_config.py` 가 `fms.db` `strategy_config` 의 현장별 활성 행을 읽는다 (바꿀 때마다 새 행, 이전 행은 비활성 = 이력, 1초 캐시). `JobCoordinator.dependency_policy`·`MissionPlanner.dependency_policy` 가 현장 선행 실패 정책을 읽고, 설정한 적이 없으면 `task.DEPENDENCY_FAILURE_POLICY`(HOLD).
- 배정 근거 (FR-S-25): 배정이 성공하면 `JobCoordinator.assignment_recorders` 가 후보 로봇별 비용 항목(GREEDY: `travel`·`floor`·`battery`·`wait`·`total`, m 환산 / COST: `travel`·`wait`·`battery`·`congestion`·`due`·`total`, 초 환산)·순위·선택 여부를 `fms.db` `assignment_log` 에 남긴다 (`assignment_log.py`, 상위 5대 + 선택 로봇, 쓴 전략·계기 `ASSIGN`). 작업 상세의 배정 근거는 `AssignmentLog.latest(job_id)` (마지막 회차 상위 3행). 기록 실패는 배정을 막지 않는다.
- 자동 충전·대기 복귀·칸 내 복구는 `JobStore.create_system` 으로 만드는 시스템 작업이다 (`Job.system`). 일반 작업과 같은 dispatch·교통·승강기 경로를 탄다. KPI·게시판·재시도에서는 구분한다.
- 충전소·주차 지점 선택은 `charger_pool.py` 한 곳에 있다. `battery.py` 가 쓴다.
- 승강기 임대는 `elevator_leases.json` 에 저장한다. `task._reconcile_elevator_leases` 가 시작할 때 주인 없는 임대를 놓되 "확인 필요"(칸 안 로봇) 표시는 남긴다.

## 로봇 사양과 적재 보고

- `fms/v1/{id}/factsheet` (retained): 모델·크기·최대 속도·트레이 수·지원 액션·프로토콜 버전·`traffic_control`. `fleet.py` 가 보관하고 `supports()`·`traffic_control()` 로 답한다. 보고하지 않는 클라이언트는 전부 지원하는 것으로 보고 `State.traffic_control` 로 판정한다.
- `State.loads`: `[{tray, payload_id}]`, 선택 필드.
- 감속 구역: `Zone.speed_limit`. 굽지 않고 `annotations.json` 으로만 전달한다. C++ `MapModel::speed_limit_at` 을 executor 가 속도 상한에 쓴다.
- 작업 전용 구역: `ZoneType.WORK`. 굽지 않는다. C++ `MapModel::open_work_zones`/`block_zones` 와 `traffic.ZonePlanner` 가 같은 규칙을 쓴다.

## 교통 제어

교통 제어는 `fms_server/traffic.py`가 맵별 이동 허가·대기 node·존을 관리하고 `JobCoordinator.lock`을 공유한다.
예약은 MQTT 발행 전에 `traffic.json`에 저장하며 TTL로 해제하지 않는다. 해제에는 새 State의 노드 통과·차체 이탈·정지 증거가 필요하다.
`Job.traffic.sources`로 삽입 노드를 원래 명령 진행률에서 제외한다. C++ MapModel은 `annotations.json`의 occupancy 경계를 읽고
planner는 노드별 `allowed_zone_ids` 이외의 존을 차체 외접원+0.1 m로 막는다. 점유 존 맵에서는 PSO를 끈다.
사각형 회전은 실제 `polygon`에 저장한다. Python/C++은 같은 중심·직교축·반너비·반높이로 점유 경계를 검사하며,
예전 예약 파일의 축 평행 경계 4개 값도 복원한다. `zone-geometry.js`는 회전 핸들·로컬 축 크기 조절·범위 검사를 맡는다.
`traffic.js`는 편집 입력을 보존하면서 정원·예약·존 상태를 표시한다. 운영·제약은 [교통 제어](traffic.md)를 따른다.

## 세부 계약 변경 시

로드맵 생성(`mapkit/roadmap.py`), 버전별 sqlite 저장(`roadmaps.py`), 그래프 A*(`planner.py`)는
기존 점유 존과 분리된 모듈이다. 명시적으로 적용한 맵은 `roadmap_jobs.py`가 기존 작업 Order에
경유점을 삽입하며, 점유 존 허가·발행·진행률 처리는 기존 경로를 따른다. API·저장 계약은
[로드맵 경로 계획](roadmap-planning.md)을 따른다.

1. Python 원본 common을 바꾸면 뷰어에 대응 사본이 있는 파일도 동기화한다.
2. 로봇 프로토콜이면 AMR-simulator 의 `include/schemas.hpp`, `src/schemas.cpp`와 생산자·소비자를 함께 확인한다.
3. 기능 설명은 해당 사용자 문서 한 곳에서 관리하고 다른 문서는 링크로 연결한다.
