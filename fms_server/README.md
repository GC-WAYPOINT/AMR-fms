# FMS 서버와 웹 UI

로드맵 초안 자동 생성(#32)·저장 API(#33 일부)·그래프 A*(#56) 및 실제 시뮬레이터 확인은
[로드맵 경로 계획](../docs/roadmap-planning.md)을 참고한다. 기존 점유 존 제어가 기본이다.
로드맵의 작업 적용 방법과 전송 경유점 축소·남는 정지 제약도 같은 문서에 설명한다.
직접 확인할 때는 [로드맵 로컬 확인 체크리스트](../docs/roadmap-validation.md)를 따른다.
큰 맵의 보수적 격자 축소와 연결 복원 범위는 위 구현 문서에 명시한다.
로드맵 저장·경로 조회는 INF-01의 공용 `fms.db`·`sql/Data.sql`·`AppDb`를 사용한다.
비활성 로드맵은 작업 배정 시 메타데이터만 조회한다. 공유 연결과 시험·CLI 연결의 차이는
[로드맵 경로 계획](../docs/roadmap-planning.md)에 설명한다.

노드·엣지 시공간 예약(#57)과 연속 통행권(#58)의 설정·예약 조회 API는
[시공간 예약](../docs/spatiotemporal-reservations.md)을 참고한다. 기본 교통 전략은 ZONE이다.

[프로젝트 시작 안내](../README.md) · [운영 제어와 관측](../docs/operations.md) · [충전과 대기 위치](../docs/charging.md) · [승강기와 층간 이동](../docs/elevators.md) · [교통 제어](../docs/traffic.md) · [AI 학습·운영](../docs/ai.md) · [Compose 배포](../deploy/demo/README.md) · [개발 구조](../docs/architecture.md)

로봇의 MQTT 상태를 수집하고 현장·맵·목적지·작업·승강기를 관리하는 FastAPI 서버다.
기존 관제 UI는 서버의 `/`, 신규 React 화면은 `/react/`, API 문서는 `/docs`에서 제공한다. React 화면의 로그인은 `/react/#/login`이고, ADMIN 전용으로 계정 관리 `/react/#/users`, 실험 시나리오 `/react/#/admin/experiments/scenarios`([실험 시나리오](../docs/experiments.md)), 장애 주입 `/react/#/admin/faults`([운영 제어](../docs/operations.md#장애-주입-api-api-067--시험용-fr-a-22))를 제공한다. 사용자 관리 API 를 쓰려면 `FMS_AUTH=1` 이어야 한다. React 에서 로그인하면 상단 「관제」 메뉴·홈의 링크로 기존 관제 화면 13개를 같은 로그인으로 쓴다 (관제 화면은 API 키가 없으면 같은 탭의 React 로그인 토큰을 쓰고, 만료되면 React 로그인으로 보낸다). 관제 화면 왼쪽 메뉴 맨 아래 「React 화면」으로 돌아온다. 기존 관제 UI에는 프런트엔드 빌드나 외부 CDN이 필요 없다.
실행에 다른 리포를 가져올 필요는 없다.

## 실행과 설정

아래 명령은 모두 **리포 루트**에서 실행한다. 설치는 루트 README를 참고한다.

```bash
.venv/bin/uvicorn fms_server.main:app --host 127.0.0.1 --port 8000
```

`http://localhost:8000/`에서 UI를 연다. 개발 중 코드 재시작이 필요하면 `--reload`를 추가한다.
파일 저장소·메모리 예약·MQTT 클라이언트를 사용하므로 **worker 1개의 단일 FMS 프로세스**로 실행한다.
브로커는 AMR-simulator 리포의 `broker/mosquitto.conf`로 띄운다 (`mosquitto -c broker/mosquitto.conf`).

## 신규 React 기본 화면

관제 화면은 React 로 옮기는 중이다 (`/react/control.html`, 소스 `frontend/src/control/`). 옮기지 않은 화면은 기존 화면으로 가는 링크가 보인다.

기존 관제 화면(`/`)은 `fms_server/static/`에서 그대로 제공한다. 신규 화면은 `frontend/`의 React/Vite 앱으로 분리되어 있다. ADMIN 계정은 사용자 관리와 함께 다음 AI·실험 관리 화면을 이용할 수 있다. 관리자 화면 목록(경로 → 화면, 상단 메뉴)은 `frontend/src/App.jsx` 의 `ADMIN_PAGES` 한 곳에 있다.

| 경로 | 화면 |
|---|---|
| `/react/#/ai/policy` | 현장별 배정 정책 가중치 조회·직접 적용·튜닝 seed 기반 추천값 계산 |
| `/react/#/ai/models` | 모델 버전별 데이터셋·하이퍼파라미터·지표·학습 곡선 비교, 모델 검색·활성화·롤백 |
| `/react/#/ai/training` | 학습 실행 진행·결과 조회와 멈춘 실행 정리 |
| `/react/#/ai/datasets` | 데이터셋 원천 실행·seed 분할·샘플 수·특징 목록 조회 |
| `/react/#/experiments/compare` | `ai.experiment_report`의 `summary.json` 표·그래프 비교 |
| `/react/#/admin/experiments/scenarios` | 실험 시나리오 작성·검증·저장, 러너 실행 명령 복사 ([실험 시나리오](../docs/experiments.md)) |
| `/react/#/admin/faults` | 시험용 장애 주입·해제 ([운영 제어](../docs/operations.md#장애-주입-api-api-067--시험용-fr-a-22)) |
| `/react/#/admin/policy` | 할당·트래픽 정책(API-080·081)과 운영 규칙(선행 실패 처리·OPT 주기 등, API-084·085) 편집 |
| `/react/#/admin/roadmap` | 로드맵 수동 편집과 저장 전 검사 ([로드맵](../docs/roadmap-planning.md#api)) |
| `/react/#/missions`, `/missions/{id}` | 미션 목록·필터·요청(미리보기)·상세·취소 (운영자 이상) |
| `/react/#/jobs/{id}` | 작업 상세: 소속 미션·선행·지표·배정 근거·타임라인 |
| `/react/#/inventory` | 자재별 수량, 자리별 컨테이너·잠금, 로봇에 실린 컨테이너 |

API 401 이면 React 가 세션 만료 화면(SC-E01)으로 보내고 다시 로그인하면 원래 화면으로 돌아간다. [로그아웃]은 서버에서 토큰을 폐기한다 (`POST /auth/logout`).
기존 관제 맵의 표시 항목 [예약 현황]은 로드맵 노드·엣지와 자원별 허가(실선)·예약 시간창(점선)을 겹친다 (FR-U-05).

빌드에는 Node.js `^20.19.0` 또는 `>=22.12.0`이 필요하다.

```bash
cd frontend
npm ci
npm run build
```

빌드 결과는 `frontend/dist/`에 생성되고, 실행 중인 FastAPI 서버가 `/react/`에서 이를 제공한다. 빌드 전에도 FMS와 기존 관제 화면은 정상 실행된다. 프런트엔드 개발 서버는 `npm run dev`로 실행하며 `http://127.0.0.1:5173/react/`에서 확인한다.

프런트엔드의 순수 데이터 변환 시험은 `npm test`, 배포 빌드 검증은 `npm run build`로 실행한다.

기존 실시간 맵(`/`)의 **혼잡 예측** 레이어는 점유 존 진입점별 예상 대기시간을 표시한다. 로봇을 선택하면 상세 카드의 **남은 주행**에서 작업 수락 배터리 기준까지 예상 운행 가능 시간을 확인할 수 있다.

| 환경변수 | 기본값 | 의미 |
|---|---|---|
| `FMS_MQTT_HOST` | `localhost` | 브로커 주소 |
| `FMS_MQTT_PORT` | `1883` | 브로커 포트 |
| `FMS_MQTT_KEEPALIVE` | `30` | MQTT keepalive, 초 |
| `FMS_MQTT_CLIENT_ID` | `fms-server` | MQTT 클라이언트 ID |
| `FMS_MQTT_REQUIRED` | `0` | MQTT 시작 오류를 예외로 올릴지 여부 |
| `FMS_ROBOT_STALE_AFTER` | `3.0` | 로봇 상태 수신 지연 기준, 초 |
| `FMS_LOST_CONFIRM_S` | `1.5` | 연결 끊김(OFFLINE·LWT)을 장애로 확정하기 전 유예, 초. 그사이 State 가 오거나 FMS 브로커 연결이 끊기면 무시 ([장애 재배정](../docs/operations.md#장애-재배정)) |
| `FMS_DATA_ROOT` | `fms_server/maps` | 현장·맵·작업 영속 데이터 경로 |
| `FMS_MAP_KEEP_VERSIONS` | `5` | 맵마다 보관할 최근 버전 수 (활성 버전은 항상 유지, 새 버전을 만들 때 오래된 것을 삭제, 0 이면 삭제 안 함) |
| `FMS_PUBLIC_URL` | `http://localhost:8000` | 로봇에 알리는 맵 다운로드 URL의 기준 |
| `FMS_ELEVATOR_SIM` | `1` | 내장 가상 승강기 사용 여부 |
| `FMS_DOOR_SIM` | `1` | 내장 가상 자동문 사용 여부 ([자동문](../docs/autodoor.md)) |
| `FMS_OBSTACLE_TTL` | `300` | 맵 전역 장애물 등록 유지 시간, 초 ([막힌 통로 우회](../docs/traffic.md#막힌-통로-우회)) |
| `FMS_OBSTACLE_CONFIRM` | `30` | 같은 자리에서 이 시간(초) 계속 보여야 장애물로 등록 |
| `FMS_OBSTACLE_VIEW_RANGE` | `1.0` | 로봇이 이 거리(m) 안인데 안 보이면 장애물을 지운다 |
| `FMS_REROUTE_WAIT` | `15` | 장애물에 막혀 이 시간(초) 서 있으면 재경로 시도 |
| `FMS_REROUTE_MAX` | `3` | 작업 하나당 재경로 최대 횟수 |
| `FMS_EVENT_RETENTION_DAYS` | `30` | 이벤트 로그(`events.db`) 보존 일수. 0 이하면 지우지 않는다 |
| `FMS_AUTH` | `0` | API 키 인증 사용 여부 ([운영 제어](../docs/operations.md#인증)) |
| `FMS_ADMIN_KEY` | (없음) | 인증을 켰는데 키가 없을 때 등록할 admin 키. 없으면 무작위 키를 로그에 찍는다 |
| `FMS_ROBOT_TOKEN` | (없음) | 로봇이 맵 번들을 받을 때 쓰는 토큰. 없으면 번들은 인증 없이 열린다 |
| `FMS_AI_DIR` | `models` | 활성 모델과 모델 카드 경로 |
| `FMS_AI_DATASET_DIR` | `datasets` | AI 데이터셋 manifest 경로 |
| `FMS_AI_TIMEOUT_MS` | `100` | AI 추론 제한 시간(ms), 초과 시 규칙값 사용 |
| `FMS_WEBHOOK_ALLOW_HOSTS` | (없음) | 내부 주소라도 webhook 을 보낼 호스트·IP (쉼표 목록, [외부 연동](../docs/operations.md#외부-연동)) |
| `FMS_WEBHOOK_ALLOW_PRIVATE` | `0` | 1 이면 사설 대역(10/8·172.16/12·192.168/16) webhook 허용. 루프백·링크 로컬은 계속 막는다 |
| `FMS_AI_ANOMALY` | `1` | 이상 탐지 주기 실행 여부 |
| `COPILOT_ENABLED`, `LLM_API_KEY`, `LLM_MODEL`, `COPILOT_TIMEOUT_S` | `0`, (없음), `claude-haiku-5-5`, `10` | AI Copilot ([AI Copilot](../docs/copilot.md)). 키는 서버 환경 변수로만 둔다 |

기본 설정에서는 MQTT에 붙지 못해도 서버는 실행되며 재연결을 시도한다.
`FMS_MQTT_REQUIRED=1`은 시작 호출의 오류를 전파하는 옵션이며, 비동기 브로커 연결 완료를 보장하지 않는다.
MQTT 연결 상태는 `/health`와 UI에서 확인한다. 다른 PC의 로봇을 연결할 때는
`FMS_PUBLIC_URL`을 로봇에서 접근 가능한 FMS 주소로 지정한다.

## 웹 UI 사용 순서

화면은 옅은 회색 작업면과 흰색 기능 패널로 구분한다. 왼쪽 메뉴는 기본으로 닫혀 있으며 상단의 **☰** 버튼으로 연다. 메뉴는 **상황 관제 / 작업 운영 / 인프라 / 운영 분석 / 설정** 순서로 기능을 묶는다. 메뉴 밖을 누르거나 `Esc`를 누르면 닫힌다.

로봇과 맵 관리는 모든 현장과 맵을 기본으로 표시한다. 현장 설정, 목적지·도킹, 엘리베이터에서도 전체 현장과 맵을 확인할 수 있다. 화면 안의 현장·맵 선택은 해당 화면에서 교통 설정, 편집, 조회 등의 대상을 지정할 때 사용한다.

1. **현장 설정**에서 현장을 만든다.
2. **맵 관리**에서 층별 맵을 업로드하고 버전을 활성화한다.
3. **로봇** 상단의 미등록 목록에서 **배정 위치 선택**을 눌러 현장과 맵을 선택하고 배정한다. 아래 배치 현황은 모든 현장을 기본으로 표시하며, 현장 필터로 좁혀 볼 수 있다. 등록된 로봇의 **맵 변경**은 변경 저장을 누르면 적용된다.
   **맵 변경**에서 다른 현장과 맵을 선택해 저장하면 기존 현장 등록이 자동으로 해제된다.
4. 로봇이 활성 맵을 받은 뒤 위치 힌트를 주고 `LOCALIZED`를 확인한다.
5. **실시간 맵**에서 목적지·구역·충전 스테이션을 추가한다.
6. **작업 프리셋**을 만들고 **작업 게시판**에서 게시하거나 로봇을 지정한다.
7. 여러 층을 쓸 때는 **엘리베이터**에서 층별 구역을 연결한다.

운영 중에 쓰는 화면:

| 화면 | 하는 일 | 설명 |
|---|---|---|
| **운영 제어** | 현장 정지·대피, 자동 충전 정책, 충전소·주차 지점 그룹 | [운영 제어](../docs/operations.md), [충전과 대기 위치](../docs/charging.md) |
| **알림** | 열린 알림 확인(ack) | [운영 제어](../docs/operations.md#알림) |
| **통계** | 작업·로봇 가동률·주행 거리·대기 시간 | [운영 제어](../docs/operations.md#통계) |
| **이력** | 조작과 상태 변화 조회 | [운영 제어](../docs/operations.md#이력) |
| **현장 설정** | 교통 정원·교착 상태, webhook, API 키 | [교통 제어](../docs/traffic.md) |

### 실시간 맵

선택한 활성 맵에 로봇·구역·목적지·충전/주차 위치를 표시한다.
드래그 이동, 휠 확대/축소, 전체 맞춤을 지원한다. 맵에 포커스가 있으면 `+`/`-`/`0`도 쓴다.
로봇이 보고한 맵 UID와 버전이 현재 맵과 일치할 때만 표시한다.

좌측 하단 **＋** 메뉴:

| 항목 | 조작 | 저장 결과 |
|---|---|---|
| 구역 | 드래그 생성, 8방향 핸들로 크기 조절, 위쪽 원형 핸들/각도 입력으로 회전 | 새 맵 버전 활성화·전달 |
| 목적지 | 클릭 위치, 드래그 방향, 좌표·각도 입력 | 현재 맵의 named location |
| 도킹 스테이션 | 위치·방향과 전진/후진 진입 지정 | 목적지 + 물리 충전기, 새 맵 버전 |
| 픽업스테이션 | 사각형 구역 → 픽업 지점 → 반납 지점 클릭·방향 지정 | 표시용 pickup 구역 + 픽업·반납 지점, 새 맵 버전 |

웹 각도 입력은 **도(°)**이며 API의 `theta`는 **라디안**이다.
웹 UI에 표시되는 X/Y/방향 좌표와 맵 편집 좌표는 소수점 셋째 자리까지 표시한다.
구역은 `주행금지(prohibit)`, `엘리베이터(elevator)`, `점유 존(occupancy)`, `작업 전용(work)` 등을 선택한다. 자동으로 대기 위치를 정하는 [노드 없는 점유구역](../docs/traffic.md#노드-없는-점유구역)과 자동문 호출 없이 양방향을 한 대씩 통과시키는 [양방향 점유 통로](../docs/traffic.md#양방향-점유-통로)도 있다. `pickup` 구역은 픽업스테이션 메뉴로만 만든다.
주행금지는 grid에 OCCUPIED로 굽고, 엘리베이터는 층간 경로 계획에 쓸 주석으로 저장한다.
감속 구역과 작업 전용 구역은 굽지 않고 `annotations.json` 으로 전달하며 로봇이 적용한다 ([감속·작업 전용 구역](../docs/traffic.md#일방통행감속-구역)).
기존 임의 다각형을 사각형으로 자동 변환하지 않는다.
금지·승강기·점유·픽업 사각형 모두 중심 기준으로 회전하며, 저장된 회전 사각형도 다시 편집할 수 있다.
X/Y는 회전 전 좌상단 좌표다. 양의 각도는 지도에서 시계 방향이며, 픽업·반납·대기·출구 node는 구역 회전에 따라 이동하지 않는다.
구역을 선택해 **구역 복사**를 누르면 같은 종류·크기·회전·대기/출구(자동문 진입점) 배치로 새 구역 편집을 연다. 복사본은 node 까지 포함한 폭만큼 원본 옆에 놓이고,
복사 편집 중에는 구역을 옮기거나 돌리면 node 도 함께 움직인다 (직접 고친 node 는 고정). 이름은 `… 복사`, 자동문 id 는 비워 새 zone_id 를 쓴다. 픽업스테이션은 복사하지 않는다.
점유 존의 대기·출구 node 는 맵에서 찍거나 목적지에서 고르고, gate 마다 대기열 자리(`gates[].queue`, 자동문은 `door_queues=[A쪽, B쪽]`)를 찍을 수 있다 ([대기열](../docs/traffic.md#대기열)).
구역 API의 선택 필드 `rotation`도 도 단위이며 기본값은 `0`이다. 저장은 기존과 같이 실제 꼭짓점 `polygon`으로 한다.

### 맵 픽셀 수정

왼쪽 메뉴 **맵 픽셀 수정**에서 현장·맵을 고르고 흰색(주행 가능)·검은색(벽) 사각형을 픽셀 칸 단위로 칠한 뒤 **맵 업데이트**를 누른다.
드래그 = 칠하기, 휠 = 확대 (8배부터 픽셀 격자), 오른쪽 드래그 또는 `V` = 이동, `B`/`W` = 색, `Cmd/Ctrl+Z` = 되돌리기. 좌표·크기(px)를 입력해 추가하거나 마지막 사각형을 고칠 수 있다.

- 고치는 파일은 활성 버전의 **원본 항법 이미지**(`fms_map.json` 의 `image` 또는 벤더 맵의 항법 PNG, 생성 맵은 보통 `edited_navi_gridmap.png`)다. 함께 올린 `grid.png` 등 다른 원본은 그대로다.
- 저장하면 새 맵 버전을 굽고 활성화해 로봇에 전달한다. 이전 버전은 남아 **맵 관리**에서 되돌릴 수 있다. 구역·목적지·충전기는 유지한다.
- 주행금지구역(붉게 표시) 아래는 칠해도 로봇용 맵에서 막힌 채다.
- 교통 예약·대기 작업이 있거나 이동 중인 로봇이 있으면 거절한다. 저장 후 주행 불가 칸에 놓인 목적지·대기 node 를 알려 준다.
- API: `GET .../maps/{map}/pixels/image` (원본 이미지), `POST .../maps/{map}/pixels` `{base_version, rects:[{x,y,width,height,color:"white"|"black"}]}` (순서대로 덧칠).

객체 상세는 선택할 때만 연다. 로봇 팝업은 상태·배터리·현재 작업과 단계 진행률을 갱신하고,
좌표·방향·맵 버전 등은 펼침 영역에 둔다. 오류·주의는 바로 표시하며 수신 지연 시 마지막 값임을 알린다.
편집 중 자동 갱신은 초안을 지우지 않고, 저장 중에는 화면 전환을 막는다.

### 목적지와 충전기

- 관리자 목적지의 이름은 현장 전체에서 유일하며 각 항목이 맵 ID와 자세를 갖는다.
- 이름 변경 시 프리셋과 좌표 스냅샷이 없는 수동 pending 작업의 참조를 갱신한다. 이미 생성된 작업의 좌표/오더와 충전기 ID는 유지한다.
- 맵의 `annotations.json` 위치는 버전에 귀속된 원본이다. **목적지·도킹**에서 가져와 작업 목적지로 등록할 수 있다.
- 일반 location API는 맵 밖/주행불가 위치를 경고로 알린다. 실시간 맵 추가 API는 맵 밖 좌표와 오래된 `base_version`을 거절한다.
- 도킹 스테이션은 현재 충전용이다. 웹 등록은 named location과 `chargers.json` 설비를 함께 만든다. 목적지 저장 실패 시 준비한 충전기 버전을 활성화하지 않는다.
- 충전기 자세는 로봇이 닿는 면 기준이다. 벽을 등지고 복도를 보는 충전기는 `BACKWARD` 진입이어야 하고, 충전기 위치는 벽에서 로봇 길이의 절반 + 여유만큼 떨어져야 한다
  (예: 길이 0.7 m 로봇이면 벽면에서 0.4 m 이상).
- 충전기는 위치·방향·진입 방향이 도킹 목적지와 일치해야 한다. `type=charger` 목적지만 등록하는 것으로 물리 충전기가 생기지는 않는다.

### 픽업스테이션

- 픽업스테이션은 **표시용 pickup 구역 1개 + 픽업 지점(node) 1개 + 반납 지점(node) 1개**다. ID는 `PS-…`이며 구역의 `zone_id`와 같다.
  로봇은 픽업 지점에서 트레이를 싣고, 반납 지점에 빈 트레이를 내려놓는다.
- 구역은 적재 장치·컨베이어 위치를 알리는 표시용이다. 굽지 않으므로 주행을 막지 않고, 진입 감지·장치 제어도 하지 않는다.
  장치가 통로를 막으면 원본 맵이나 주행금지구역으로 따로 표현한다.
- 픽업 지점은 `type=pickup`, 반납 지점은 `type=tray_return`이며 둘 다 `zone_id`를 가진 named location이다.
  구역 밖(인접)이어도 되며 맵 범위 안 FREE 셀이어야 한다. FREE 셀은 로봇이 실제로 도달할 수 있다는 보장이 아니다.
  두 지점이 같은 셀이면 거절하고, 1 m 미만이면 경고한다(로봇 여러 대 운영 시 겹침).
- 생성은 새 맵 버전을 준비 → 두 지점 저장 → 활성화 순서다. 지점만 옮기면 맵 버전을 바꾸지 않는다.
- 이름은 **목적지·도킹**에서 픽업 지점 이름을 바꾼다(스테이션 ID 유지). 반납 지점은 `{스테이션 이름} 반납`으로 함께 바뀐다.
  일반 목적지·구역 API로 픽업·반납 지점 생성·삭제·위치·종류 변경, pickup 구역 수정·삭제는 거절한다.
- 프리셋·미완료 작업이 참조하면 삭제를 거절한다(409). 진행 중 작업이 참조하면 픽업 지점 이동을 거절한다.
- 목록 API는 활성 맵 구역과 `locations.json`을 대조한다. 중단 등으로 한쪽만 남은 스테이션은 `status=broken`과 사유를 보여주며 편집은 막고 삭제로 정리한다.
  반납 지점이 없는 스테이션(반납 지점 도입 전)도 `broken`이다. 이 경우만 구역 선택 → **반납 지점 추가**로 편집할 수 있다.
- 일반 작업의 `pickup` 명령은 아직 스테이션 참조를 강제하지 않는다.

### 재고 (자재·컨테이너)

- 자재 코드와 컨테이너(로봇이 싣는 박스·카트, `container_id` 가 action 의 payload_id)를 API 로 등록하고 보관 슬롯에 처음 배치한다 (FR-A-24). 데이터는 업무 DB `fms.db` 의 `item`·`container`·`inventory_log` 에 있다. 재고 웹 화면은 신규 화면이라 `frontend/` React 로 만든다 (INF-02, 아직 없다).
- 보관 슬롯은 용도가 「보관 슬롯」(`type=storage`)인 목적지다. 컨테이너는 컨테이너가 없는 보관 슬롯에만 놓을 수 있다.
- 버퍼(`type=buffer`)는 스테이션에서 회수한 컨테이너를 잠시 두는 목적지다. 회수·교체 미션이 내려놓을 곳으로 고른다 ([미션 분해](../docs/architecture.md#미션-분해-missionspy)).
- 자재 코드는 현장과 무관하게 유일하다. 컨테이너는 현장에 속하고 `container_id` 는 전체에서 유일하다 (영문·숫자로 시작, 영문·숫자·`_.-`, 64자 이하).
- 자재가 있으면 수량 1 이상·`STORED`, 자재가 없으면 수량 0·`EMPTY`(빈 컨테이너)로 등록한다. 등록마다 `inventory_log` 에 `REGISTER` 가 남는다.
- 일괄 등록의 행은 CSV `container_id, item_code, qty, location` 과 같은 열이다 (실험 시나리오의 초기 재고와 같은 형식). 행마다 자재 존재·슬롯 용도·빈 슬롯·중복을 검사하고, 틀린 행이 하나라도 있으면 아무것도 등록하지 않고 행 번호와 원인을 돌려준다.
- 응답의 `created_at`·`updated_at` 은 다른 API 처럼 ISO 8601 UTC 문자열이다 (DB 에는 epoch 초로 저장). `qty` 는 JSON 정수만 받는다.
- 로봇이 pickup·drop 명령(`params.payload_id` = 컨테이너)을 마치면 위치를 바꾼다 (FR-S-19): PICK 은 로봇 위·`IN_TRANSIT`, DROP 은 그 목적지에 스테이션이면 `AT_STATION`, 그 밖에는 자재가 있으면 `STORED`·없으면 `EMPTY`. DROP 한 자리의 슬롯 잠금을 푼다. 이력은 `inventory_log` 에 PICK·DROP(미션 잠금·해제는 LOCK·UNLOCK)으로 남는다.
- 같은 보고를 다시 받아도 결과가 같다. 기록된 위치와 다르면 보고대로 바꾸고 `inventory.mismatch` 이벤트·`inventory_mismatch` 알림을 남긴다. 재고에 없는 payload 는 미션 작업일 때만 불일치로 본다.
- 보정 (FR-A-25, 관리자): 실제와 다른 위치·상태를 사유(필수)와 함께 고친다. 둘 수 있는 자리는 보관 슬롯·스테이션·버퍼이고, 상태를 안 주면 위치에 따라 정한다 (스테이션 `AT_STATION`, 그 밖에는 자재가 있으면 `STORED`·없으면 `EMPTY`). 미션에 잠겼거나 이동 중(`IN_TRANSIT`)이면 409, 옮길 자리에 다른 컨테이너가 있거나 다른 미션이 잡은 자리면 409. 장애로 로봇 위에 남은 컨테이너(`HOLD`)는 내려놓은 위치를 지정해 고친다. `inventory_log` 에 ADJUST(사용자·사유, 상태가 바뀌면 사유 뒤에 `[상태 A→B]`)와 `inventory.adjusted` 이벤트가 남는다.
- 보관 슬롯 목적지를 지우거나 이름을 바꿔도 컨테이너의 위치는 따라 바뀌지 않는다 (보정으로 고친다).

## 맵 입력과 버전

| 입력 | 필수 파일 | 좌표계 기준 |
|---|---|---|
| SLAM 벤더 맵 | `grid_cfg.grid` + 항법 PNG | grid_cfg의 ox/oy, scale, 크기 |
| 생성 맵 | `fms_map.json` + image가 가리키는 PNG | JSON의 해상도·원점·크기·임계값 |

둘 다 있으면 `grid_cfg.grid`를 우선한다. 생성 맵은 이미지 크기와 메타데이터의 일치를 검사한다.
이미지를 열기 전에 해상도 0.001~1.0 m/px, 픽셀 수 1억 이하(0.05 m/px 로 500 m × 500 m)인지 보고 벗어나면 422 다 (압축 폭탄 PNG 방지).
`location_meta.json`, `zone_meta.json`, `map_meta.json`, `chargers.json`은 선택 파일이다.
위치·구역 파일이 없으면 빈 annotations를 만든다. 생성 맵의 image는 같은 폴더의 파일명이어야 한다.

- `map_id`: FMS 가 업로드 때 발급하는 UUID. 저장 폴더명, API 경로, `fms_map.json.name`, `annotations.json.map_id`, manifest 에 같은 값이 들어간다.
- `map_uid`: 로봇이 보고하는 맵 ID. `map_id` 와 같은 값이다.
- `name`: 사람이 읽는 표시 이름(예: `floor-1`). `map.json` 에 저장하며 현장 안에서 유일하다. 직접 준 이름이 겹치면 409, 파일에서 가져온 이름이 겹치면 `floor-1 (2)` 처럼 번호를 붙인다.
- `version`: 메타·구운 이미지·주석과 선택 충전기 파일의 내용 해시를 결합한 12자 값. 주석의 map_version 필드는 순환 해시를 피하도록 별도 처리한다.
- 동일 입력·동일 정리 설정은 동일 버전으로 저장한다.
- 원본은 `source/`에 보존하고 로봇에는 `navi_gridmap.baked.png`를 전달한다. `fms_map.json.image`도 이 파일을 가리킨다.
- 구역 이동·축소·삭제는 source로 다시 굽는다. 이전 baked 이미지를 재입력하면 삭제한 금지 영역이 남으므로 사용하지 않는다.
- `despeckle` 기본값은 0이다. 현재 제거 픽셀은 OCCUPIED→UNKNOWN이므로 FREE 주행 영역을 넓히지 않는다.

### 업로드와 내려받기

- `POST .../maps`: `map_id` 를 비우면 새 맵(UUID 발급), 기존 UUID 를 주면 그 맵의 새 버전이다(없으면 404). `name` 은 선택. 파일 묶음 또는 zip 1개를 받는다.
- zip 은 최상위 폴더를 벗기고 하위 폴더(`bundle/`)·숨김 파일을 버린다. 푼 크기는 200 MB 이하.
- `GET .../maps/{map}/export`: 재업로드할 수 있는 전체 zip. `{map_id}/` 에 원본(구역·충전기 편집 반영), `map.json`(이름·버전·despeckle), `fms_locations.json`(그 맵의 목적지), `{map_id}/bundle/` 에 로봇용 파일이 들어간다. `{map_id}` 폴더는 AMR-simulator `maps/` 에 풀어 그대로 열 수 있다(구역·금지영역이 구워진 맵은 `bundle/`).
- 새 맵으로 올리면 `fms_locations.json` 의 목적지를 복원한다. 현장에 같은 이름의 목적지가 있으면 건너뛰고 경고한다. 기존 맵의 새 버전을 올릴 때는 목적지를 바꾸지 않는다.

### 옛 데이터 변환

UUID 도입 전의 맵(관리자 id 폴더)은 **FMS 서버를 끄고** 리포 루트에서 한 번 변환한다. data_root 를 `<data_root>.backup-시각` 으로 복사한 뒤 폴더·파일·참조(`site.json`, `locations.json`, `jobs.json`, `traffic.json` 등)를 바꾼다. `events.db` 이력은 옛 id 로 남는다.

```bash
.venv/bin/python tools/migrate_map_uuid.py --dry-run
.venv/bin/python tools/migrate_map_uuid.py
```

맵 활성화·배정 변경은 MQTT SET_MAP으로 알리고, 파일 자체는 HTTP 번들로 전달한다.
로봇이 배정 맵의 UID/활성 버전을 보고해야 작업을 배정한다.

맵 검증 CLI는 **리포 루트**에서 실행한다. `--write`는 벤더 좌표계에서 메타를 생성하거나 검증한 메타를 저장한다.

```bash
.venv/bin/python -m fms_server.mapkit.ingest maps/gen_loop
```

## 작업 프리셋과 게시판

프리셋은 단계 목록을 재사용하는 템플릿이다. 이동·대기·충전 도킹·주차를 순서대로 구성한다.
`wait`는 직전 위치를 사용하며 첫 단계에는 목적지를 지정해야 한다. 웹 편집기는 이동 뒤에 대기를 추가한다.

```json
{"name":"순회 후 도킹","commands":[
  {"type":"move","target":"a1"},
  {"type":"move","target":"a2"},
  {"type":"wait","duration":10},
  {"type":"move","target":"a3"},
  {"type":"docking","target":"충전소-A","params":{
    "entry":"BACKWARD","undock_distance":0.6,"speed":0.2,"min_charge":80
  }}
]}
```

목적지는 사전에 등록한다. 게시할 때 명령·목적지 좌표·맵을 작업에 복사하므로 이후 프리셋 수정/삭제에 영향을 받지 않는다.
`parking`은 같은 진입 설정을 쓰되 충전기와 `min_charge`를 요구하지 않는다.
`min_charge`는 도킹 완료 조건이 아니라 **다음 작업을 받을 수 있는 배터리 기준**이다.
충전 도킹 완료는 실제 접점 확인으로 판정한다.

### 배정 정책과 상태

- 프리셋 publish에 robot_id가 없으면 자동 배정 게시판에 pending으로 등록한다. 있으면 해당 로봇에 즉시 배정을 시도한다.
- 하차칸처럼 여러 곳 중 아무 곳이나 되는 목적지는 target 을 `group:<묶음 이름>` 으로 쓰면 배정 때 FMS 가 고른다. 경로 정책이 `rule`/`ai` 면 혼잡을 예상해 작업 순서도 바꾼다 ([교통 제어](../docs/traffic.md#경로-정책오더-분산목적지-묶음-fr-s-15)).
- FMS는 1초 주기로 우선순위가 높은 작업부터(같으면 게시 순) 확인하고, 비용이 낮은 로봇부터 가용 후보를 검사한다. 순서·비용·그룹·시작 시각·마감은 [충전과 대기 위치](../docs/charging.md) 참고.
- MQTT 연결, 같은 현장, 현재 배정 맵의 UID/활성 버전, 최신 ONLINE 상태, AUTO·위치 확인·정지 해제·작업 없음, 배터리>0, 점검 중 아님, 현장 정지·대피 중 아님 조건을 확인한다.
- 목적지가 다른 층이면 [승강기 경로](../docs/elevators.md)를 계획한다. 로봇이 목적지와 같은 층이어야만 하는 것은 아니다.
- 후보가 없으면 pending과 대기 이유를 유지한다. `/jobs`로 만든 작업은 `auto_assign: true` 를 줄 때만 자동 배정한다.
- 자동 충전·대기 위치 복귀·칸 내 복구는 FMS 가 만드는 시스템 작업(`system`)이다. 게시판에서는 접혀 있다.

```text
(blocked →) pending (⇄ planned) → assigned → working → success / failed
                             취소 요청 → canceling → canceled
```

- `planned`(사전 배정, FR-S-21): COST·OPT 전략이고 운영 규칙 `preassign` 이 켜졌을 때, 비는 로봇이 없어 남은 작업을 작업 중인 로봇에 미리 정한 상태다 (`planned_robot`, 로봇당 1건, 오더는 아직 없음). 그 로봇이 비면 바로 오더를 보낸다 (대피·정지 중이거나 목적지 동시 접근 상한이 차 있으면 planned 로 기다린다). 재배치·로봇 장애 때 pending 으로 돌아간다 ([설명](../docs/architecture.md)). 취소할 수 있고 우선순위 변경은 pending 만 된다.

#### 선후관계 (FR-S-20)

- `POST /jobs` 의 `depends_on`(선행 job_id 목록)에 끝나지 않은 작업이 있으면 `blocked` 로 만든다. blocked 는 종료 상태가 아니고 자동·수동 배정 대상이 아니며 취소할 수 있다.
- 선행이 모두 `success` 가 되면 `pending` 으로 풀린다(`job.unblocked` 이벤트). 이미 모두 success 면 처음부터 pending 이다.
- 없는 작업, 다른 현장 작업, 이미 failed·canceled 인 작업을 선행으로 주면 409. 새 작업만 기존 작업을 가리키므로 순환은 생기지 않는다.
- 선행이 failed·canceled 가 되면 `task.DEPENDENCY_FAILURE_POLICY`(값은 `strategy_config.on_predecessor_failed` 와 같음)에 따른다. 기본 `HOLD`(운영자 확인)는 후속을 blocked 로 두고 `job.dependency_failed` 경고를 남긴다. `CASCADE_CANCEL` 은 후속(그 후속까지)을 취소한다. 설정 화면은 운영 규칙(FR-A-23)에서 붙인다.
- 끝나지 않은 선행을 [재시도](../docs/operations.md#실패-작업-재시도)하면 기다리던 작업의 선행이 새 작업으로 옮겨진다. 기다리는 작업이 있는 선행은 삭제할 수 없다.
- 선후관계는 작업과 같은 `jobs.json` 의 `depends_on` 에 저장한다 (fms.db `job_dependency` 는 쓰지 않는다).

assigned는 로봇 수신 확인 전에도 예약을 유지한다. assigned/working/canceling 작업은 중복 배정·삭제할 수 없다.
액션 단계는 노드 도착이 아니라 FINISHED 보고로 진행률을 계산한다.
수신 여부가 불명확한 작업은 자동 재게시하지 않는다. 다층 실행의 stage와 한계는 승강기 안내를 참고한다.

## REST와 실시간 API

서버 실행 후 `/docs`에서 최신 요청/응답 스키마를 확인한다.
아래 경로는 `/api/v1` 기준이며 `{site}`는 site_id, `{map}`은 map_id(UUID)다.

| 경로 | 메서드 | 역할 |
|---|---|---|
| `/sites` / `/sites/{site}` | GET·POST / GET·DELETE | 현장 |
| `/sites/{site}/maps` / `.../maps/{map}` | GET·POST / GET | 맵 업로드·목록·상세 |
| `.../maps/{map}/manifest`, `/bundle`, `/files/{filename}` | GET | 메타·번들·파일, version 쿼리 지원 |
| `.../maps/{map}/export` | GET | 재업로드용 전체 zip, version 쿼리 지원 |
| `.../maps/{map}/activate` | POST | 맵 버전 활성화 |
| `/sites/{site}/robots` / `.../robots/{id}` | GET·POST / PUT·DELETE | 로봇 등록·재배정 |
| `/sites/{site}/locations` / `.../locations/{name}` | GET·POST / GET·PUT·DELETE | 목적지와 이름 변경. PUT 에 `wait_point`·`max_inbound` (대기 지점·동시 접근 상한, [교통 제어](../docs/traffic.md#location-대기-지점동시-접근-제한-fr-s-24)) |
| `.../maps/{map}/locations`, `/docking-stations` | POST | 맵에서 직접 추가, base_version 검사 |
| `.../maps/{map}/zones` / `.../zones/{id}` | POST / PUT·DELETE | 사각형 구역, base_version 검사 |
| `/sites/{site}/pickup-stations` | GET | 픽업스테이션 목록과 연결 상태(ok/broken) |
| `.../maps/{map}/pickup-stations` / `.../pickup-stations/{id}` | POST / PUT·DELETE | 구역+픽업·반납 지점 동시 편집 (`node`, `return_node` 필수), base_version 검사 |
| `/items` | GET·POST | 자재 목록(`with_stock`, `site_id` 로 상태별 수량)·등록 (중복 409) |
| `/sites/{site}/containers` | GET·POST | 컨테이너 목록(`page`·`size`·`item_code`·`location_id`·`robot_id`(`*`=로봇에 실린 것)·`status`·`locked`)·일괄 등록 `{containers:[{container_id, item_code?, qty, location}]}`. 틀린 행이 있으면 422 `{detail:{errors:[{row, container_id, reason}]}}` |
| `/sites/{site}/containers/{id}` | PATCH | 재고 보정 `{location?, status?, reason}` (관리자, [재고](#재고-자재컨테이너)). 잠김·이동 중·대상 자리 점유 409, 없는 컨테이너 404 |
| `/sites/{site}/inventory/slots` | GET | 슬롯 현황 (FR-U-20, API-175): 보관 슬롯·스테이션·버퍼마다 `{name, role, map_id, container_id, item_code, qty, status, reserved_mission_id, reserved_job_id}`. `map_id` 로 거른다. `reserved_job_id` 는 그 자리에서 들거나 그 자리로 가는 끝나지 않은 작업 중 가장 먼저 만든 것 |
| `/sites/{site}/inventory/logs` | GET | 재고 이력(관리자): `page`·`size`·`container_id`·`event`(REGISTER·PICK·DROP·ADJUST·LOCK·UNLOCK)·`from`·`to`(ISO 8601), 최신순 `{items:[{log_id, ts, container_id, event, from, to, job_id, user, reason}], total}` |
| `/sites/{site}/missions` | GET | 미션 목록 (API-160): `page`·`size`(≤100)·`status`(쉼표로 여럿)·`mission_type`·`station`·`run_id`·`from`·`to` → `{items[{code, jobs_done, jobs_total, eta, due_risk, …}], page, size, total}`. `eta` 는 현장 최근 성공 작업 평균 × 남은 작업 수의 근사 |
| `/sites/{site}/missions/{id}` | GET | 미션 상세 (API-162): 하위 작업(상태·선행·재시도)·`picks`(선택 근거)·`eta`·`due_slack_s` |
| `/sites/{site}/missions` | POST | 미션 요청 `{mission_type, station, item_code?, priority?(1~5, 기본 3), due_at?(ISO 8601)}` → 201 `{mission_id, status, pending_reason, jobs[], inbound_count, …}`. 재고·빈 자리가 없으면 `PENDING`(사유)으로 접수. 회수·반환할 컨테이너가 없으면 409, 그 밖의 잘못된 요청 422 (FR-U-08) |
| `/sites/{site}/missions/{id}/cancel` | POST | 미션 취소 (FR-U-11): 미션 `CANCELED`·잠금 해제, 끝나지 않은 하위 작업 취소(실행 중이면 CANCEL_ORDER). 로봇이 이미 실은 컨테이너는 가장 가까운 빈 버퍼로 내려놓는 정리 작업(같은 로봇, 우선순위 5)을 만든다 → `{canceled_jobs, cleanup_jobs, warnings}`. 빈 버퍼가 없으면 `warnings` 와 `mission_cleanup_needed` 알림. 이미 끝난 미션 409 |
| `/sites/{site}/missions/preview` | POST | 미리보기: 요청과 같은 본문 → `{feasible, reason, picks, steps[{container_id, from, to, depends_on}]}`. 잠그거나 저장하지 않아 실제 요청 때 결과가 달라질 수 있다 (API-164) |
| `/sites/{site}/config/dispatch` | GET·PUT | 운영 규칙 (FR-A-23, API-084·085, 변경은 관리자): `preassign`·`reassign_threshold_pct`(5~50)·`reassign_max`(0~5)·`reassign_lock_sec`(0~10)·`opt_period_sec`(2~30)·`opt_limit_sec`(0.2~3)·`default_max_inbound`(1~5)·`on_predecessor_failed`(HOLD·CASCADE_CANCEL)·`pending_retry_sec`(5~60). 바꿀 항목만 보내고 범위 밖이면 422. 모두 반영된다: 사전 배정·재배치 항목(COST·OPT), `opt_limit_sec`(OPT 풀이 제한 시간), 동시 접근 상한(전략과 상관없이, 작업 장소), 선행 실패 정책(작업 선후관계·미션 상태), PENDING 미션 재분해 주기. 실험 실행 중이면 409 |
| `/sites/{site}/config/strategy` | GET·PUT | 할당·트래픽 정책 (FR-A-12, API-080·081, 변경은 관리자): `allocator`(GREEDY·COST·OPT)·`weights`{travel·wait·battery·congestion·due}(0~10)·`topk`(1~10)·`use_ai_congestion`·`congestion_lambda`(0~10)·`integrated_cost`·`dry_run_budget_ms`(50~5000)·`exclude_anomaly_robots`·`traffic_control`(ZONE·RESERVATION·NONE)·`lookahead_nodes`(1~5)·`safety_margin_sec`(0~3)·`deadlock_check_sec`(1~10)·`deadlock_alert_sec`(5~600). 바꿀 항목만 보낸다 (422 범위, 409 실험 실행 중, `config.strategy_changed` 이벤트에 before·after). 반영: 전략·가중치·`topk`·AI 대기 가산·통합 비용(`integrated_cost`·`dry_run_budget_ms`, FR-S-22: COST·OPT 이고 RESERVATION 맵이면 1차 비용 상위 `topk` 후보만 예약 테이블 시험 계산으로 대기 포함 도착 시각 순 재정렬, 주기당 시간 상한) ([할당 전략](../docs/architecture.md)). OPT 는 선택 의존성 ortools 가 필요하고, 없으면 COST 로 대체된다. 교통 항목(`traffic_control`·`lookahead_nodes`·`safety_margin_sec`)은 맵별 `PUT .../maps/{map}/traffic` 설정이 없는 맵의 기본값이다 (맵 설정 > 현장 정책 > 기본값, RESERVATION 은 작업용 로드맵이 있는 맵에만). GET 응답 `maps` 에 맵별 실제 값 |
| `/sites/{site}/presets` / `.../presets/{id}` | GET·POST / PUT·DELETE | 작업 프리셋 |
| `.../presets/{id}/publish` | POST | `{}` 자동 배정 / `{"robot_id":"AMR-001"}` 직접 배정 |
| `/sites/{site}/jobs` / `.../jobs/{id}` | GET·POST / GET·PATCH·DELETE | 작업 생성·조회, pending 우선순위 변경. 생성에 `external_id`(멱등)·`auto_assign`·`depends_on`(선행, [선후관계](#선후관계-fr-s-20)) |
| `.../jobs/{id}/detail` | GET | 작업 상세 (SC-U06): 소속 미션·선행 상태·지표(할당 대기·수행·교통 대기·재경로·지연 재계산·교착 회피)·이벤트 타임라인·마지막 배정 근거 |
| `.../jobs/{id}/dispatch`, `/cancel`, `/retry` | POST | 수동 배정·취소·종료된 작업 재시도 |
| `/sites/{site}/elevators` / `.../elevators/{id}` | GET·POST / GET·PUT·DELETE | 승강기 연결·운행 상태 |
| `.../elevators/unlinked` | GET | 연결되지 않은 구역 |
| `.../elevators/{id}/recover`, `/fault` | POST | 칸 내 복구 / 장애 주입(내장 시뮬레이터) — [승강기](../docs/elevators.md) |
| `/robots`, `/robots/{id}`, `/robots/stream` | GET, GET, WebSocket | 플릿 상태와 변경 스트림 |
| `/robots/{id}/init-position` | POST | 위치 힌트 |
| `/robots/{id}/pause`, `/resume`, `/reset-error` | POST | 로봇 즉시 명령 |
| `/robots/{id}/actions` | POST | 로봇 명령 API-065: `{action: PAUSE·RESUME·EMERGENCY_STOP·RELEASE_ESTOP·RESET_ERROR, reason?}` → 202. 비상정지·해제 ([운영 제어](../docs/operations.md#로봇-명령-api-api-065--비상정지해제-fr-u-13)) |
| `/robots/{id}/faults` | POST | 장애 주입·해제 API-067 (admin): `{fault: SPEED_DEGRADE·BATTERY_DRAIN·POSE_NOISE·STALL·FATAL·CLEAR, factor?, sigma?, prob?, stall_sec?, ramp_sec?, duration_sec?, error_type?, target?}` → 202 `{fault_id}` ([운영 제어](../docs/operations.md#장애-주입-api-api-067--시험용-fr-a-22)) |
| `/robots/faults` | GET | 진행 중 장애 주입 목록 (admin) |
| `/experiments/scenarios`, `/{id}`, `/validate` | GET, POST, PUT, DELETE | 실험 시나리오 YAML 검증·저장 (FR-A-18, ADMIN, [실험 시나리오](../docs/experiments.md)) |
| `/sites/{site}/ops`, `/pause`, `/resume`, `/evacuation` | GET, POST | 현장 정지·대피 |
| `/sites/{site}/charging`, `/charging/spots` | GET·PUT, GET | 자동 충전 정책 / 충전소·주차 지점 점유 |
| `/sites/{site}/schedules` / `.../schedules/{id}` | GET·POST / PUT·DELETE | 프리셋 예약 실행 |
| `.../maps/{map}/traffic` | GET·PUT | 정원·교착·정체·경로 교차 — [교통 제어](../docs/traffic.md) |
| `/events`, `/events/stream` | GET, WebSocket | 이력 조회 / 실시간 이벤트 |
| `/events/export` | GET | 이벤트 CSV 내보내기 (API-121, admin): `/events` 와 같은 필터, 오래된 것부터, UTF-8 BOM, 10만 행 초과 422 |
| `/sites/{site}/kpi` | GET | 통계 |
| `/alerts`, `/alerts/{id}/ack` | GET, POST | 알림 |
| `/webhooks` / `/webhooks/{id}` | GET·POST / PUT·DELETE | 외부 통지 (admin) |
| `/auth/login`, `/auth/me`, `/auth/keys`, `/auth/keys/{name}` | POST, GET, GET·POST, DELETE | 로그인 (`FMS_AUTH=1`)·API 키 (admin) |
| `/auth/logout` | POST | 자기 로그인 토큰 폐기 → 204 (API-002, 역할 무관). API 키로 부르면 아무것도 지우지 않는다 |
| `/users`, `/users/{id}`, `/users/{id}/password` | GET·POST, GET·PATCH·DELETE, POST | 계정 관리·비밀번호 초기화 (admin API 키) |
| `/ai/status`, `/ai/models`, `/ai/datasets` | GET | AI 상태·모델·데이터셋 |
| `/copilot/ask`, `/copilot/status` | POST, GET | AI Copilot 질의 (API-190, OPERATOR 이상·`FMS_AUTH=1`)·켜짐 여부 — [AI Copilot](../docs/copilot.md) |
| `/ai/models/reload`, `/activate`, `/rollback` | POST | 모델 재로드·활성화·롤백 (admin) |
| `/ai/training-runs` | GET·POST·PATCH | 학습 실행과 epoch 진행 기록 |
| `/ai/predict/wait`, `/ai/predict/battery` | POST | 운영과 같은 예측·규칙 대체 경로 |

운영 제어·이력·알림·통계·webhook·인증의 절차와 규칙은 [운영 제어와 관측](../docs/operations.md), 충전·대기 위치·예약은 [충전과 대기 위치](../docs/charging.md)에 있다.

등록·업로드 예시는 **리포 루트**에서 실행한다. 브로커·FMS는 별도 터미널에서 먼저 켠다.

```bash
curl -X POST http://localhost:8000/api/v1/sites \
  -H 'Content-Type: application/json' --data '{"site_id":"demo","name":"데모 현장"}'
curl -X POST http://localhost:8000/api/v1/sites/demo/maps \
  -F 'name=hall' -F 'activate=true' \
  -F 'files=@maps/empty_hall1/fms_map.json' \
  -F 'files=@maps/empty_hall1/edited_navi_gridmap.png'
curl -X POST http://localhost:8000/api/v1/sites/demo/robots \
  -H 'Content-Type: application/json' --data '{"robot_id":"AMR-001","map_id":"<업로드 응답의 map_id>"}'
```

## 저장 구조

`FMS_DATA_ROOT` 아래에 저장한다. 기본 디렉터리 `fms_server/maps/`는 gitignore 대상이다.

```text
events.db                   # 이벤트 로그·알림·webhook 대기열 (sqlite3, WAL)
fms.db                      # 업무 DB: 사용자·미션·재고·예약·로드맵·실험·AI 기록 (sqlite3, 스키마 sql/Data.sql)
elevator_leases.json        # 승강기 임대와 "확인 필요" 표시
webhooks.json               # webhook 등록
auth.json                   # API 키 해시 (FMS_AUTH=1 일 때)
sites/{site_id}/
  site.json                 # 로봇 배정(점검·그룹 포함), 현장 정지·대피 상태(ops)
  locations.json
  presets.json
  jobs.json
  elevators.json
  charging.json             # 자동 충전 정책 (저장한 현장만)
  schedules.json            # 예약 실행
  maps/{map_id}/            # map_id = UUID
    map.json                # 표시 이름
    active
    {version}/
      fms_map.json
      navi_gridmap.baked.png
      annotations.json
      manifest.json
      chargers.json             # 충전기가 있는 버전만
      source/                   # 원본, 번들에는 제외
```

## 코드 위치와 검증

| 모듈 | 책임 |
|---|---|
| `main.py`, `config.py` | 수명 주기와 설정 |
| `sites.py`, `locations.py`, `presets.py` | 현장·목적지·템플릿 저장 |
| `fleet.py`, `mqtt_client.py`, `coordinator.py` | 상태 수집과 맵 동기화 |
| `task.py`, `allocator.py`, `route.py`, `assign.py` | 작업 상태·자동 배정·층간 계획·로봇 비용 순위 (전략 GREEDY/COST, [설명](../docs/architecture.md)) |
| `assignment_log.py` | 배정 근거 기록: 후보별 비용 항목·순위·선택 ([설명](../docs/architecture.md)) |
| `traffic.py` | 정원·점유 존 예약, 교착·정체 감지, 경로 교차 예고 |
| `battery.py`, `charger_pool.py`, `scheduler.py` | 자동 충전·대기 복귀, 충전소·주차 지점 선택, 예약 실행 |
| `elevators.py`, `elevator_ctl.py`, `elevator_sim.py` | 승강기 연결·제어(임대 영속화·대기열)·시뮬레이션 |
| `events.py`, `robot_events.py`, `kpi.py`, `alerts.py`, `webhooks.py` | 이벤트 로그와 그 위의 통계·알림·외부 통지 |
| `appdb.py`, `sql/Data.sql` | 업무 DB `fms.db` 연결과 스키마 ([설명](../docs/architecture.md#업무-db-fmsdb)) |
| `inventory.py` | 자재·컨테이너 등록과 초기 배치, 미션 잠금 ([재고](#재고-자재컨테이너)) |
| `missions.py`, `api/missions.py` | 미션 분해: 템플릿·컨테이너/슬롯 선택·잠금·작업 생성 ([설명](../docs/architecture.md#미션-분해-missionspy)), 미션 요청·미리보기 API |
| `auth.py` | API 키와 역할 |
| `users.py`, `api/users.py` | `fms.db` 계정 CRUD, bcrypt 비밀번호와 관리자 권한 검사 |
| `mapkit/` | 입력 검증·주석·맵 굽기·버전 저장 |
| `api/`, `static/` | REST/WebSocket과 웹 UI |

검증 명령은 **리포 루트**에서 실행한다. 테스트는 MQTT 포트와 데이터 루트를 격리한다.

```bash
.venv/bin/python -m pytest fms_server/tests/ -q

# NFR-08: 핵심 모듈 5개의 분기 포함 커버리지(각 80% 이상)
.venv/bin/python -m pytest -q fms_server/tests \
  --cov=fms_server.task --cov=fms_server.traffic \
  --cov=fms_server.assign --cov=fms_server.battery \
  --cov=fms_server.ai_adapter --cov-branch --cov-report=term-missing
```

2026-12-03 로컬 전체 시험 기준으로 417개가 통과했고, 핵심 모듈 커버리지는
`task 85%`, `traffic 85%`, `assign 91%`, `battery 82%`, `ai_adapter 85%`다.

맵별 동시 이동 대수 제한과 점유 존의 한 대씩 통과는 [교통 제어](../docs/traffic.md)를 따른다.
기본 ZONE은 점유 존을 사용하며, 별도 RESERVATION 전략은 로드맵 시간창과 연속 통행권을 사용한다.
교착은 감지·알림하되 자동 해소 범위가 좁다.
전체 제약과 해결 기록은 [알려진 문제](../docs/known-issues.md)에 모아 둔다.
