# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

이 리포에서 일하는 AI 코딩 에이전트용 안내. 기준일 2026-12-09 (`v0.9.1` 이후). 프로젝트 목적과 앞으로의 방향은 [docs/direction.md](docs/direction.md), 실험·시험 절차는 [test-guide](../AMR-simulator/docs/test-guide.md).

## 개요

AMR 플릿 관리 서버(FMS, Python/FastAPI). 2026-11-08 에 makerton(대회 리포)의 `fms_server/`, `common/` 을 파일 복사로 옮겨 시작했다 (이력 없음).
로봇 클라이언트(C++)·뷰어·브로커 설정은 형제 폴더 `../AMR-simulator` (public 리포)에 있다. 택배(LastGate 보관소 배송) 기능은 makerton 리포에만 있고 이 리포에서는 뺐다.

## 작업 규칙

- 사용자는 한국어로 소통한다. 주석·문서도 한국어로 쓰고 기존 스타일을 따른다.
- push, 태그, GitHub 리포 설정 변경은 사용자 확인 후에 한다.
- 기능을 바꾸면 `fms_server/README.md`(사용법·API)와 `docs/` 해당 문서도 같이 고친다. 기능 설명은 한 문서에만 두고 나머지는 링크로 연결한다.
- `CLAUDE.md` 와 `AGENTS.md` 는 머리말만 다른 사본이다. 한쪽을 고치면 다른 쪽도 같이 고친다.
- 끝난 계획·임시 메모 md 는 리포에 두지 않고 지운다 (계획은 `docs/roadmap*.md`, 제약은 `docs/known-issues.md` 한 곳). 임시 파일은 스크래치 폴더에 둔다.
- 팀장 로컬 작업은 `main` 에서 하고, 사용자가 지시하기 전에는 push·태그 하지 않는다. 시험 재시작·브라우저 시험은 사용자가 지시할 때만 한다.
- 단일 프로세스·worker 1개 전제다 (파일 저장소 + 프로세스 내부 락).
- FMS 는 로봇을 시뮬레이션하지 않는다. 로봇에 대해 아는 것은 MQTT 로 받은 State/Connection(`fleet.py`)뿐이고, 로봇별 경로계획은 로봇이 한다.

## Git 운영 (팀 개발, 2026-12-02~)

- `origin` = `GC-WAYPOINT/AMR-fms` (public). 작업 단위는 GitHub 프로젝트 `GC-WAYPOINT/projects/3` 의 Task 이슈(`[요구ID] 기능`)다.
- 구성원별 브랜치 `dev/<이름>` (minjun·minseok·sihyun·taehyun·daehwan)에서 구현하고 push 만 한다 (PR 을 올리지 않는다). 팀장(DaeHwanZZang)이 각 브랜치를 리뷰해 `main` 에 직접 병합하고 태그를 붙인다.
- 브랜치 최신화는 `git merge origin/main` 으로 한다. 공유 브랜치라 rebase·force push 를 하지 않는다.
- 매일 23시 병합 (PR 없음): 작업 시작 때 `git fetch origin && git merge origin/main`, 22시까지 `dev/<이름>` 에 push 하고 이슈에 요약·시험 결과를 댓글로 남긴다. 덜 된 작업은 push 하지 않는다. 충돌 나는 브랜치는 보류, 작성자가 다음 날 푼다. 브랜치에는 버전·태그를 붙이지 않고 점검일 전날 병합 뒤 팀장이 `main` 에 붙인다 (두 리포 같은 번호 `v0.x.y`).
- 커밋 첫 줄 `[요구ID] 내용`, 본문 `Refs #이슈`, task 를 끝낸 커밋은 `Closes #번호` (main 에 병합되면 이슈가 닫힌다). push 전에 pytest 전체 통과.
- 구성원 에이전트 작업 절차·보드 상태 변경·기술 결정(sqlite 유지, 점유 존 교통 유지 + 로드맵 예약은 전략 스위치, 화면은 `frontend/` React, `static/` 옛 관제 화면은 `/legacy` 예비용)은 [docs/team-agent-guide.md](docs/team-agent-guide.md).

## 명령 (리포 루트)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # Python 3.11+
.venv/bin/uvicorn fms_server.main:app --host 127.0.0.1 --port 8000   # UI: / , API 문서: /docs , 상태: /health
.venv/bin/python -m pytest fms_server/tests/ -q                      # 전체 (약 24분, 백그라운드로 돌리고 기다리지 않는다)
.venv/bin/python -m pytest fms_server/tests/test_task.py -q          # 파일 하나
.venv/bin/python -m pytest fms_server/tests/test_task.py::test_이름 -q   # 테스트 하나 (-k 패턴도 가능)
node --test fms_server/tests/zone-geometry.test.js                   # JS 기하 테스트
.venv/bin/python -m fms_server.mapkit.ingest maps/gen_loop           # 맵 폴더 검증 CLI
```

- 린터·포매터·타입체커 설정은 없다. 검증은 pytest 와 node 테스트로 한다.
- 전체 테스트가 느린 이유는 `TestClient(app)` 를 쓰는 테스트마다 lifespan 종료(스레드 join)에 2~3초가 걸려서다. 작업 중에는 관련 파일만 돌리고 마지막에 전체를 돌린다.
- 테스트는 리포 루트에서 돌려야 한다: `maps/641931de9eae7cecb34d5765`, `maps/gen_loop` (AMR-simulator 에서 복사한 고정 맵)을 상대경로로 읽는다.
- `conftest.py` 가 MQTT 포트(18859, 아무도 안 듣는 포트)와 데이터 루트(임시 폴더)를 격리한다. `fms_server.config` 는 import 시점에 환경변수를 읽으므로 설정은 import 전에 정해져야 한다.
- 환경변수(`FMS_MQTT_HOST`, `FMS_DATA_ROOT`, `FMS_PUBLIC_URL`, `FMS_ELEVATOR_SIM` 등)는 `fms_server/README.md` 표와 `fms_server/config.py` 참고. 브로커 없이도 서버는 뜬다.
- 브로커·로봇은 AMR-simulator 리포 루트에서 띄운다: `mosquitto -c broker/mosquitto.conf -v`, `./robot_client --id AMR-001 --host 127.0.0.1`.

### 테스트 작성 패턴

- API 테스트: `with TestClient(app) as c:` 로 lifespan 을 띄운 뒤 `app.state.sites = SiteRegistry(tmp_path)` 로 갈아끼운다. lifespan 에서 registry 를 캡처한 객체(`app.state.coordinator._registry`, `app.state.broadcaster._registry` 등)도 같이 바꿔야 한다 (`test_sites_api.py` 의 `client` fixture 참고).
- 로직 테스트: `JobCoordinator` 를 가짜 `Mqtt` 클래스(발행을 리스트에 모음)와 `tmp_path` 저장소로 직접 만든다 (`test_presets_allocator.py` 의 `env` fixture 참고). 로봇 보고는 `tests/factories.py` 의 `make_state`/`make_connection` 을 `fleet.apply_state` 에 넣어 흉내 낸다.

## 계약 (가장 주의)

- `common/` 이 원본이다: `schemas.py`(로봇 Order/InstantAction/State), `map_model.py`, `map_annotations.py`, `elevator_proto.py`.
- 사본: AMR-simulator `viewer/common/` 의 앞 세 파일 (바이트 동일해야 함, `test_common_sync.py` 가 검사. 사본 폴더가 없으면 skip, 위치는 `AMR_SIM_DIR` 로 바꿀 수 있다). C++ `include/schemas.hpp`/`src/schemas.cpp` 는 수동 포팅.
- 로봇 프로토콜을 바꾸면 순서: 이 리포 `common/` 수정 -> `cp` 로 AMR-simulator `viewer/common/` 갱신 -> C++ 포팅 -> 양쪽 리포 각각 커밋. 한쪽만 바꾸면 State 파싱(`extra=forbid`)에서 깨진다.
- MQTT 토픽:
  - 로봇: `fms/v1/{id}/{order,instant,state,connection,factsheet}` (factsheet 는 retained, 선택). 맵은 `SET_MAP` instant action 의 URL 로 번들 zip 을 로봇이 받아간다 (`FMS_PUBLIC_URL`).
  - 자동문: `door/v1/{door_id}/{state,cmd}` (`common/door_proto.py`, 내장 시뮬레이터 `FMS_DOOR_SIM=1`). 맵에는 `type=occupancy` + `door` 필드로 저장해 로봇은 일반 점유 존으로 본다 ([docs/autodoor.md](docs/autodoor.md)).
  - 승강기: `elev/v1/{elevator_id}/{state,cmd}` (`common/elevator_proto.py`). 내장 시뮬레이터(`FMS_ELEVATOR_SIM=1`, 기본)와 외부 `tools/elevator_sim.py` 가 같은 계약을 쓴다.
- 단위: API 의 `theta` 는 라디안, 웹 입력과 구역 `rotation` 은 도(°).

## 구조

세부는 [docs/architecture.md](docs/architecture.md), 기능별로 [docs/traffic.md](docs/traffic.md)·[docs/autodoor.md](docs/autodoor.md)·[docs/elevators.md](docs/elevators.md)·[docs/pickup-station.md](docs/pickup-station.md), 제약은 [docs/known-issues.md](docs/known-issues.md), 미구현 기능 계획은 [docs/roadmap.md](docs/roadmap.md). 요약:

- `main.py` lifespan: 저장소·MQTT·맵 코디네이터·작업 코디네이터·승강기 제어기/내장 시뮬레이터·배정 루프를 만들어 `app.state` 에 싣는다. `api/` 라우터는 전역 객체 대신 `request.app.state.*` 로 꺼내 쓴다.
- `task.py`(작업 상태·Order·다층 stage), `route.py`(층간 계획), `allocator.py`(1초 배정), `traffic.py`(맵별 정원·점유 존 예약, `traffic.json`).
- `mapkit/`: `store.py` 버전 저장, `ingest.py` 검증, `bake.py` 주행금지 굽기, `chargers.py`.
- `events.py`(이벤트 로그 `events.db`) 위에 `robot_events.py`·`kpi.py`·`alerts.py`·`webhooks.py`. `auth.py`(API 키, 기본 꺼짐)와 `users.py`/`api/users.py`(fms.db 계정·bcrypt 비밀번호, admin API 키 보호).
- `appdb.py`(업무 DB `fms.db`, `app.state.db`): 새 데이터(사용자·미션·재고·예약·로드맵·실험·AI 기록)는 여기에 만든다. 스키마 원본은 `sql/Data.sql` ([docs/architecture.md](docs/architecture.md#업무-db-fmsdb)). 재고(자재·컨테이너·잠금)는 `inventory.py`, 미션 분해는 `missions.py` ([docs/architecture.md](docs/architecture.md#미션-분해-missionspy)).
- `copilot.py`·`api/copilot.py`: AI Copilot (FR-U-21, API-190). LLM(Claude)이 GET 조회 도구 6종만 프로세스 안 ASGI 로 불러 근거와 함께 답한다. 쓰기·명령 경로를 도구에 넣지 않는다 (NFR-15). `FMS_AUTH=1` 로그인 사용자만, React 패널만 ([docs/copilot.md](docs/copilot.md)).
- `experiments.py`·`api/experiments.py`: 실험 시나리오 YAML 검증(줄 번호)·저장 (FR-A-18, `experiment_scenario`, [docs/experiments.md](docs/experiments.md)). `/api/v1/experiments` 는 admin 권한.
- `assign.py`(로봇 비용 순위), `battery.py`·`charger_pool.py`(자동 충전·대기 복귀, 기본 꺼짐), `scheduler.py`(예약 실행), `api/ops.py`(현장 정지·대피). 사용법은 [docs/operations.md](docs/operations.md)·[docs/charging.md](docs/charging.md).
- 웹 UI 는 React 한 앱이다. `frontend/`에서 빌드해 `/react/`로 제공하고 `/` 는 그리로 넘긴다. 관제 화면은 `frontend/src/control/`, 업무·관리자 화면은 `frontend/src/`. 옛 관제 UI(`static/` 의 순수 HTML/JS)는 `/legacy` 에 예비로 남기고, 빌드가 없으면 `/` 도 이 화면을 낸다. static 에 새 기능을 넣지 않는다. `tests/zone-geometry.test.js` 는 node 로 돈다.
- 영속 데이터는 전부 `FMS_DATA_ROOT`(기본 `fms_server/maps/`, gitignore) 아래에 있다. 현재 상태는 JSON 파일, 이력은 `events.db`, 새 데이터는 `fms.db`. 배치는 `fms_server/README.md` "저장 구조" 참고. 맵 버전은 맵마다 최근 5개만 남는다(`FMS_MAP_KEEP_VERSIONS`, 활성 버전 항상 유지). 학습용벤더 현장 맵 3종(cleanroom2·angled·textile, 활성 버전만)은 `site_maps/` 에 있고 다른 PC 에서는 `tools/restore_site_maps.py` 로 데이터 폴더에 복사한다.

### 스레드와 락

- 스레드: paho 네트워크 스레드(State 수신 -> `Fleet` 리스너 호출), asyncio 루프(REST/WebSocket), `job-allocator`(1초), `elevator-sim`, `event-log`(이벤트 commit·구독자 호출), `webhooks`(전송).
- 새 주기 로직은 스레드를 만들지 않고 `allocator.py` 1초 루프의 tick 목록에 얹는다 (로봇 이벤트·교통 안전·배터리·예약 실행·알림).
- `EventLog.record()` 는 큐에 넣기만 한다. 어느 스레드·락 안에서 불러도 된다. 구독자(`add_listener`)는 `event-log` 스레드에서 불리므로 거기서 코디네이터 락을 잡고 오래 일하지 않는다.
- `Fleet` 리스너는 paho 스레드에서 불린다. 그 안에서 블로킹하거나 asyncio 객체를 직접 만지지 않는다 (`api/broadcaster.py` 처럼 `call_soon_threadsafe` 로 넘긴다).
- 작업 상태 변경(배정·취소·진행·교통 전이)은 모두 `JobCoordinator.lock`(RLock) 안에서 한다. `traffic.py` 의 호출도 이 락을 전제로 한다.
- 락 순서: `JobCoordinator.lock -> _EDIT_LOCK -> LocationStore._lock`. 거꾸로 잡지 않는다.
- `AppDb.lock`(업무 DB)은 가장 안쪽 락이다. `transaction()` 안에서 다른 락을 잡거나 코디네이터를 부르지 않는다.

### 헷갈리기 쉬운 개념

- 맵 식별자: `map_id`(FMS 가 발급하는 UUID, 폴더명·파일 내부 id) / `map_uid`(로봇이 State 로 보고하는 값, `map_id` 와 같다) / `name`(표시 이름, `map.json`, 현장 안 유일) / `version`(내용 해시 12자). 로봇이 배정 맵의 `map_uid` 와 활성 `version` 을 보고해야 작업이 배정된다. 옛 데이터는 `tools/migrate_map_uuid.py` 로 변환한다.
- 맵 편집(구역·목적지·픽업스테이션)은 `base_version` 으로 낙관적 잠금을 한다. 어긋나면 409. 편집은 새 버전을 만들고, 굽기는 항상 `source/` 원본에서 다시 한다 (이전 baked 이미지를 재입력하면 지운 금지 영역이 남는다).
- 작업은 게시 시점에 명령·목적지 좌표·맵을 복사한 스냅샷이다. 이후 프리셋·목적지 수정이 기존 작업에 반영되지 않는 것이 의도다.
- 시스템 작업(`Job.system`: charge / staging / recover)은 FMS 가 만든다. 일반 작업과 같은 경로로 실행하되 게시판·KPI·재시도에서 구분한다.
- 현장 정지·대피는 로봇을 세울 뿐 교통 예약·승강기 임대를 풀지 않는다 (퇴장 증거가 아니다). 취소된 작업도 자동 재게시하지 않는다.
- `assigned` 는 로봇 수신 확인 전에도 예약을 유지한다. 수신 여부가 불명확한 작업은 자동 재게시하지 않는다 (중복 실행 방지). 예외: 연결 끊김(OFFLINE·LWT)·오류(ERROR·FATAL)로 실패한 작업은 복제해 재배정하고, 원래 로봇은 옛 오더 취소 확인 전까지 배정에서 뺀다 ([장애 재배정](docs/operations.md#장애-재배정)). STALE 은 복제하지 않는다. 교통 예약도 TTL 로 풀지 않고 새 State 의 증거(노드 통과·차체 이탈·정지)로만 푼다.
- API 오류 규약: 도메인 예외 `*NotFound` -> 404, `*Error` -> 422, 버전·상태 충돌 -> 409.

### 로드맵·시공간 예약 (FR-A-07/08, FR-S-05~07)

- 로드맵: `api/roadmaps.py`(API), `mapkit/roadmap.py`(골격화), `roadmaps.py`(sqlite), `planner.py`(A*), `roadmap_jobs.py`(작업 경로 연결). 생성은 초안이고 명시 저장한다. 기본은 점유 존이며 `use_for_jobs` 를 켠 맵만 로드맵을 쓴다 (`RoadmapStore.is_enabled_for_jobs()` 는 메타데이터만 조회). 계약은 [docs/roadmap-planning.md](docs/roadmap-planning.md).
- 예약: `reservations.py`(시간표), `reservation_strategy.py`(사용권·복원·스냅샷). 기본 ZONE 을 유지하고 RESERVATION 은 다음 N노드 연속 허가를 진행 보고로 확장한다. 허가는 줄이지 않고 시간 만료로 풀지 않는다. 미해제 사용권이 있으면 맵·로봇 배정 편집과 작업 삭제를 막는다. 설정·API 는 [docs/spatiotemporal-reservations.md](docs/spatiotemporal-reservations.md).

### AI 경로·문 선택 (route_policy)

- 정책 `distance` / `rule` / `ai`. `ai` 는 존 예측 대기(`ai/`, 모델 `models/congestion/*`, 활성 모델 `models/active.json`)를 경로 비용과 오더 순서에 쓰되, 존에 대기·예약·점유가 있을 때만 AI 값을 쓰고 나머지는 규칙값이다. 설명은 [docs/ai.md](docs/ai.md), 평가 절차는 [test-guide](../AMR-simulator/docs/test-guide.md).

### 성능 규칙 (배정 루프)

- 배정 루프(`allocator.py`)가 `JobCoordinator.lock` 을 오래 쥐면 MQTT State 처리·대시보드가 같이 밀려 존 허가가 늦어지고 처리량이 2~3배 떨어진다 (2026-12-09 원인). 락 안에서 A*·파일 읽기·큰 JSON 직렬화를 하지 않는다.
- 구간 경로 예측은 `traffic.leg_forecast` 가 캐시 미스면 즉시 근사값을 돌려주고 `_leg_worker` 스레드가 락 밖에서 계산한다. 같은 구간 예측과 경로 벌점의 현장 공통 값(진행 작업·최근 생성 수)은 1초 기억한다(`PENALTY_MEMO_S`): 대기 작업 × 묶음 칸마다 다시 구하면 배정 주기가 3~8초가 된다. 후보 로봇 거리(`route.path_distances`)는 목적지별 거리장을 scipy 로 구해 기억한다 (2026-12-12 cleanroom2 에이징). pending 작업마다 `JobStore.list()`(이력 수천 건 정렬)를 부르지 않는다: 진행 중 작업은 `in_progress()`, 주기 공통 목록은 한 번만 만든다 (staging 선점이 그랬다). 맵 manifest·모델·목적지 파일은 mtime 캐시(`mapkit/store.py`, `locations.py`)를 거친다. jobs.json 은 락 밖에서 쓴다 (`FMS_JOBS_PERSIST_DELAY`).
- 2초 넘는 배정 주기·tick 구간은 경고 로그(`SLOW_STEP_S`, `SLOW_TICK_S`)로 남는다. 원인 추적은 `FMS_PROFILE_ALLOC=1` (배정 스레드 스택 표본). `faulthandler.dump_traceback_later` 는 쓰지 않는다 (프로세스가 멈춘다).
- 성능을 건드리면 [test-guide](../AMR-simulator/docs/test-guide.md) 의 같은 조건 30분 시험으로 시간당 완료·느린 주기 수를 전후 비교한다.
