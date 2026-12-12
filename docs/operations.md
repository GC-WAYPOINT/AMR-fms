# 운영 제어와 관측

[프로젝트 시작 안내](../README.md) · [FMS](../fms_server/README.md) · [알려진 문제](known-issues.md)

현장을 운영하면서 쓰는 기능의 절차를 모았다: 로봇 즉시 명령, 현장 정지, 대피, 점검 모드, 재시도, 이력·알림·통계, 외부 연동, 인증.
자동 충전·대기 위치·예약 실행은 [충전과 대기 위치](charging.md)에 있다.

로봇 등록과 맵 재배정 절차는 [웹 UI 사용 순서](../fms_server/README.md#웹-ui-사용-순서)를 참고한다.

## 로봇 즉시 명령

실시간 맵에서 로봇을 눌러 여는 상세 창에 **일시정지 / 재개 / 오류 해제 / 비상정지 / 비상정지 해제** 버튼이 있다.

| API | 로봇에 보내는 명령 | 거절 |
|---|---|---|
| `POST /api/v1/robots/{id}/pause` | `PAUSE` | state 를 못 받은 로봇 404 |
| `POST /api/v1/robots/{id}/resume` | `RESUME` | 일시정지가 아니거나, 로봇에서 건 일시정지(`pause_source=LOCAL`)거나, 현장 정지·대피 중이면 409 |
| `POST /api/v1/robots/{id}/reset-error` | `RESET_ERROR` | 404 |

- 일시정지는 작업을 유지한다. 재개하면 이어서 간다.
- 로봇 화면·버튼으로 건 일시정지(LOCAL)는 FMS 가 풀 수 없다. 로봇에서 해제한다 (프로토콜 규칙).
- 응답은 발행 여부뿐이다. 결과는 로봇 State 로 확인한다.

### 로봇 명령 API (API-065) — 비상정지·해제 (FR-U-13)

`POST /api/v1/robots/{id}/actions {action, reason?}` 하나로 `PAUSE`·`RESUME`·`EMERGENCY_STOP`·`RELEASE_ESTOP`·`RESET_ERROR` 를 보낸다.
상세 창의 비상정지·해제 버튼이 이 API 를 쓴다 (비상정지는 확인 대화상자 MSG-031 뒤).
위 개별 경로는 예전 호환용으로 남겨 두었고, 이 API 만 연결·상태 검사를 더 한다.

| 응답 | 경우 |
|---|---|
| 202 `{action_id, robot_id, action, accepted_at}` | 즉시 명령 발행 (MQ-02, QoS 1). `action_id` 는 `ESTOP-…`·`RELESTOP-…` 처럼 명령별 접두어 |
| 404 `ERR-3003` | state 를 못 받은 로봇 |
| 409 `ERR-4004` | ONLINE 이 아님 (OFFLINE·STALE·LOST) |
| 409 `ERR-4007` | 이미 같은 상태 (비상정지 중 비상정지, 비상정지 아닌데 해제, 이미 일시정지) 또는 `RESUME` 거절 조건(위 표) |
| 422 | 모르는 `action`·필드 |

- 비상정지(`EMERGENCY_STOP`)는 로봇의 e-stop 래치를 건다. 로봇은 EMERGENCY 로 보고하고, 오더·작업·교통 예약은 그대로 남는다. 교통 제어는 EMERGENCY 동안 통행권을 늘리지 않는다.
- 해제(`RELEASE_ESTOP`)하면 로봇이 현재 위치에서 다시 계획해 남은 노드를 이어 간다. FMS 는 다음 State 부터 통행권 확장을 다시 한다.
- `reason` 은 이벤트 로그(`robot.command`)에 남고, 비상정지면 로봇에도 `params.reason` 으로 간다.

### 장애 주입 API (API-067) — 시험용 (FR-A-22)

`POST /api/v1/robots/{id}/faults` 로 로봇 시뮬레이터에 장애를 넣고 뺀다. **admin 권한**이다 (인증을 켰을 때). 실험 러너와 장애 주입 화면(SC-A16, `/react/#/admin/faults`)이 쓴다. 로봇 쪽 동작은 AMR-simulator `robot/include/faults.hpp` (SIM-10).

| `fault` | 파라미터 (생략 시 기본값) | 로봇 동작 |
|---|---|---|
| `SPEED_DEGRADE` | `factor` (0,1], 기본 0.6 | 최고 속도를 factor 배로 |
| `BATTERY_DRAIN` | `factor` [1,20], 기본 3 | 배터리 소모를 factor 배로 |
| `POSE_NOISE` | `sigma` [0,5] m, 기본 0.3 | 보고 위치에 가우시안 잡음 (실제 주행은 그대로) |
| `STALL` | `prob` [0,1] 기본 0.1, `stall_sec` > 0 기본 2 | 움직이는 중 초당 prob 확률로 stall_sec 동안 멈춤 |
| `FATAL` | `error_type` (기본 `INJECTED_FATAL`) | 즉시 FATAL 오류, 오더 폐기. 해제는 `RESET_ERROR`(API-065) |
| `CLEAR` | `target` (없으면 점진 이상 전부) | `CLEAR_FAULT` |

- 점진 이상 4종은 공통으로 `ramp_sec`(램프, 0 = 바로 최대)·`duration_sec`(지속, 없거나 0 = 해제할 때까지, 최대 86400)을 받는다.
- 응답 202 `{robot_id, fault_id, fault, action_id, cleared}`. 404 `ERR-3003`(state 없음), 409 `ERR-4004`(ONLINE 아님), 422 `ERR-2001`(값 범위·유형에 안 맞는 파라미터).
- 주입마다 `fault_id`(`F-0001`…, 서버 재시작 때 다시 1부터)를 매기고 이벤트 `fault.injected`·`fault.cleared`(reason `CLEARED`·`EXPIRED`·`REPLACED`)를 남긴다. 설계서의 FAULT_INJECTED·FAULT_CLEARED 이고, AI-3 이상 탐지 평가 라벨의 원본이다. 로봇은 점진 이상을 State 로 보고하지 않는다.
- 같은 로봇에 같은 유형을 다시 넣으면 로봇이 덮어쓰므로 앞의 주입은 `REPLACED` 로 닫힌다. `duration_sec` 이 지나면 로봇이 스스로 풀고 FMS 는 1초 tick 에서 `EXPIRED` 를 남긴다.
- `GET /api/v1/robots/faults` 는 진행 중 점진 이상 목록 `{faults: [{fault_id, robot_id, fault, params, started_at, ends_at, remaining_sec, …}]}` 이다 (설계서 API 표에 없는 화면 보조 API).
- 비상정지 뒤 2초 안에 EMERGENCY 보고가 없으면 `estop_timeout` 알림을 연다 (MSG-032, 아래 알림 표).
- 전체 비상정지(API-066, FR-U-14)는 아직 없다. 현장 단위로는 아래 현장 정지(`PAUSE`)를 쓴다.

## 현장 정지

**운영 제어** 화면의 "현장 정지"는 등록 로봇 전부(또는 선택한 맵의 로봇)에 `PAUSE` 를 보낸다.

| API | 동작 |
|---|---|
| `GET /api/v1/sites/{site}/ops` | 지금 정지·대피 상태 |
| `POST /api/v1/sites/{site}/pause` `{map_id?, reason}` | 정지. `map_id` 를 주면 그 맵만 |
| `POST /api/v1/sites/{site}/resume` | 재개 |

정지 중에는:

- 게시판 작업을 배정하지 않는다. 대기 이유에 "현장 정지 중"이 보인다.
- 나중에 접속하는 로봇에도 `PAUSE` 를 보낸다 (10초 쿨다운). 개별 재개(`/robots/{id}/resume`)는 409 로 막는다.
- **교통 예약과 승강기 임대는 그대로 둔다.** 정지는 로봇이 자리를 비웠다는 증거가 아니다.
- 상태는 `site.json` 의 `ops` 에 저장한다. 서버를 다시 띄워도 정지가 유지된다.

재개는 **현장 정지로 세운 로봇만** 푼다. 그 전에 운영자가 따로 세워 둔 로봇과 LOCAL 일시정지는 건드리지 않는다.

## 대피

`POST /api/v1/sites/{site}/evacuation` `{active, reason, mode}`. 화재 경보 같은 건물 신호는 같은 REST 를 건물 시스템이 호출한다 (별도 MQTT 토픽은 없다. 인증을 켰다면 operator 키를 발급해 준다).

| mode | 동작 |
|---|---|
| `pause` (기본) | 모든 로봇을 제자리에 세운다. 현장 정지와 같되 해제 전까지 현장 재개·개별 재개를 막는다 |
| `pullover` | 배정을 멈추고 진행 중 작업을 취소한 뒤, 유휴가 된 로봇을 **같은 층의 가장 가까운 빈 주차 지점**으로 보낸다 |

- pullover 는 층을 옮기지 않는다. 대피 중에는 승강기 신규 임대를 금지한다.
- 승강기 칸 안에 있는 로봇의 작업은 **하차까지 진행**한 뒤 취소한다.
- 주차 지점(목적지 용도 "주차 지점")이 없거나 다 찼으면 로봇은 그 자리에 선다. 이력에 남는다.
- 해제해도 취소된 작업을 **자동으로 다시 게시하지 않는다** (중복 실행 방지). 응답과 운영 제어 화면에 목록만 보인다. 작업 이력에서 "재시도"로 다시 만든다.

## 점검 모드

로봇 화면의 "점검 전환" 또는 `PUT /api/v1/sites/{site}/robots/{id}` `{in_service: false, note}`.

- 점검 중인 로봇에는 새 작업을 배정하지 않는다 (자동·수동·자동 충전 모두).
- 진행 중인 작업은 끝까지 수행한다.
- 맵 재배정·층 이동으로도 점검 상태·메모·그룹은 유지된다.

로봇의 한 줄 상태(`RobotView.display_status`): `working` 수행 중 / `idle` 대기 / `charging` 충전 / `manual` 수동 / `service` 점검 / `error` 오류 / `offline` 미접속.

## 장애 재배정

FR-S-10 (설계서 UC-S05, 2026-12-05 팀장 결정: 조건부 자동 재배정).

- 복제: 로봇 연결 끊김(connection `OFFLINE`·LWT `CONNECTION_BROKEN`) 또는 오류(`ERROR` 상태·`FATAL` 오류)로 진행 중 작업이 끝나면 원래 작업은 `failed`(사유), 같은 명령의 새 `pending` 작업(`retry_of` = 원래 작업, `job.reassigned` 이벤트)을 만든다. 배정 루프가 다음 tick(1초)에 다른 로봇에 배정한다.
- 복제 안 함: STALE(보고만 늦음, `robot_offline` 알림만)·다른 오더로 전환(수신 불명확)·운영자 취소·시스템 작업(충전·대기 위치).
- 돌아온 로봇: 장애 뒤 그 로봇은 배정에서 빠진다. 옛 오더를 이어 가려고 하면 `CANCEL_ORDER` 를 보내고(2초 간격), State 의 `order_id` 가 비면 다시 배정 대상이 된다 (`robot.fault_cleared`). 수동 배정도 막는다.
- FMS 를 재시작해 배정 제외 목록을 잊었어도 같다: 로봇이 보고한 `order_id` 의 작업이 `failed`·`pending` 이거나 다른 로봇 담당이면 그 로봇을 배정에서 빼고 오더를 취소한다 (`robot.orphan_order` 이벤트). 작업을 찾을 수 없는 오더(수동 `send_order` 등)와 성공·취소로 끝난 작업의 오더는 건드리지 않는다.
- 끊김은 `FMS_LOST_CONFIRM_S`(기본 1.5초) 뒤에 장애로 확정한다. 그사이 로봇 State 가 다시 오거나 FMS 자신의 브로커 연결이 끊기면 장애로 보지 않는다 (`robot.disconnect_ignored`): 브로커가 종료될 때 접속 중인 로봇 전부의 LWT 를 내보내므로, 바로 확정하면 브로커 재시작만으로 모든 작업이 실패·복제된다. 이때 정말 죽은 로봇은 STALE 로 남아 `robot_offline` 알림이 열린다.
- 끊김 소식이 늦게 와도 작업을 복제하지 않는다: 마지막 State 보다 1초 넘게 오래된 timestamp 의 `OFFLINE` 은 버린다. LWT(`CONNECTION_BROKEN`)는 접속 시각이 찍혀 있어 거르지 않지만, 그 뒤에 State 가 또 오면 로봇을 다시 ONLINE 으로 본다.
- 배정은 오더를 보내기 전에 `jobs.json` 에 바로 쓴다 (`FMS_JOBS_PERSIST_DELAY` 를 켜도). 쓰기 창 안에서 FMS 가 죽어도 재시작 후 같은 작업을 다른 로봇에 또 배정하지 않는다.
- 적재 후 장애: PICK 을 마치고 DROP 전에 장애가 나면 복제하지 않는다 (다른 로봇은 그 컨테이너를 들 수 없다). `fault_loaded` 알림을 내고, 로봇이 돌아와 오류 없이 오더를 비우면 원래 목적지로 내려놓는 DROP_ONLY 작업(drop 하나, 같은 로봇, `retry_of` = 원래 작업)을 만든다. 움직일 수 없으면 운영자가 처리한다.
- 배터리 위험 반납: 자동 충전이 켜져 있고, 작업을 쥔 로봇이 배터리 `critical` 미만으로 60초(`battery.CRITICAL_BAIL_AFTER`) 넘게 서 있으면(대기열·허가 대기) 위와 같은 장애 처리로 작업을 반납시킨다 (`charge.bail` 이벤트, 사유 `배터리 위험 …`). 옛 오더 취소 확인 뒤 자동 충전이 충전소로 보낸다. 움직이는 로봇과 시스템 작업은 건드리지 않는다.
- 미션 작업이면 복제·DROP_ONLY 가 `retry_of` 로 원래 미션 자리를 이어 받아 미션이 보류되지 않는다.

## 실패 작업 재시도

작업 이력의 "재시도" 또는 `POST /api/v1/sites/{site}/jobs/{id}/retry`. 종료된 작업의 명령을 복사해 새 pending 작업을 만든다 (`retry_of` 에 원본).
원본을 선행으로 기다리던 blocked 작업은 새 작업을 기다리게 된다 ([선후관계](../fms_server/README.md#선후관계-fr-s-20)).

- 좌표는 **지금 목적지**로 다시 잡는다. 원본이 게시판 작업이면 새 작업도 게시판에 오른다.
- 시스템 작업(자동 충전·대기 복귀)은 409 — 조건이 되면 다시 만들어진다.

## 이력

모든 조작과 상태 변화는 `{FMS_DATA_ROOT}/events.db` (sqlite3)에 쌓인다. **이력** 화면 또는 `GET /api/v1/events?site=&robot=&job=&kind=&severity=&since=&until=&after_id=&limit=`.

- `kind` 는 쉼표로 여러 개, `job.` 처럼 점으로 끝나면 접두어다.
- 로봇 State 는 변화만 남긴다 (상태·연결·일시정지·모드·위치 추정·오류·배터리 10 % 단위). 상태별 시간과 주행 거리는 1분마다 `robot.usage` 로 남는다.
- 운영자 조작에는 `actor` 가 남는다: 인증을 켰으면 API 키 이름, 아니면 요청 헤더 `X-FMS-Actor` 또는 `operator`.
- `FMS_EVENT_RETENTION_DAYS`(기본 30)가 지난 이벤트는 하루 한 번 지운다.

| 접두어 | 내용 |
|---|---|
| `job.` | 배정·시작·완료·실패·취소·재시도·우선순위·마감 초과·선점 |
| `robot.` | 상태 변화, 명령, 점검, 사용량 |
| `traffic.` | 대기·예약·해제·교착·정체·회수·경로 교차 예고 |
| `elevator.` | 임대·반납·장애·예비 전환·확인 필요·복구 |
| `site.`, `map.`, `zone.`, `schedule.` | 운영 조작 |
| `charge.`, `staging.` | 자동 충전·대기 복귀 |
| `alert.`, `webhook.`, `auth.` | 알림·연동 |

### 존 대기와 배정 스냅샷 (분석·학습용 필드)

점유 존 대기 시간을 이벤트만으로 다시 계산할 수 있게 남긴다. 설계서 3장(혼잡 예측 특징·라벨)이 이 필드를 쓴다.

| 이벤트 | 필드 | 뜻 |
|---|---|---|
| `traffic.wait` / `traffic.wait_end` | `reason`, `zone_id`, `gate_id`, `phase`, (끝) `seconds`, `outcome` | 대기 구간 하나. 이유·존·gate·단계 중 하나라도 바뀌면 구간을 끊고 새로 연다. `outcome`: `next`(다른 대기로 넘어감) / `clear`(허가) / `reorder`(오더 재구성) / `stage`(다층 단계 전환) / `success`·`failed`·`canceled`(작업 종료) |
| | `phase` | `approach` 대기 node 로 주행 중(서 있지 않음) · `at_wait` 대기 node 에 정지 · `before_wait` 대기 node 앞에서 멈춤 · `floor` 층 정원 · `map` 맵·위치 확인 |
| `traffic.at_wait` | `zone_id`, `gate_id`, `approach_s`, `zone_busy` | 그 통과에서 대기 node 에 처음 멈춘 순간. `approach_s` = 대기 node 예약부터 도착까지 |
| `traffic.reserve` (존) | `zone_id`, `gate_id`, `queued_s` | 진입 허가. **`queued_s` = 대기 node 도착 -> 허가 = 존 대기 시간** |
| `traffic.release` | `held_s` | 예약을 잡고 있던 시간. 존이면 진입 허가 -> 출구 통과(존 통과 시간) |
| `job.assigned` | `snapshot`, `reroutes` | 배정 순간 FMS 가 알던 값: `soc`, `x`, `y`, `moving_robots`, `floor_cap`, `jobs_posted_3m`, `pending`, `robots`, 지날 존마다 `zones[]` = `queue_len`(대기 node 에 선 다른 로봇, 양방향 합) · `queue_len_dir`(같은 gate) · `before_wait` · `reserved_ahead`(이 존을 앞으로 지날 다른 작업) · `occupied` · `occ_elapsed_s` · `entries_1m/3m` · `avg_pass_s`(최근 10회) · `passes_n`. 이 작업 자신은 빼고, 이 작업이 예약을 잡기 전에 잰다 |

- 통계의 교통 대기 평균은 `approach` 구간을 뺀 `traffic.wait_end` 로 계산한다.
- `entries_*`·`avg_pass_s` 의 이력은 메모리에만 있다. 서버를 다시 띄우면 0 부터 다시 센다.
- 2026-11-26 이전 기록은 `traffic.wait_end.seconds` 에 대기 node 까지 주행 시간이 섞여 있고 첫 대기가 빠져 있다. 학습에 쓰지 않는다.

## 알림

**알림** 화면 또는 `GET /api/v1/alerts?site=&open=`, `POST /api/v1/alerts/{id}/ack`. 같은 대상의 알림은 열린 것이 하나뿐이다.

| 규칙 | 조건 | 닫힘 |
|---|---|---|
| `robot_error` | ERROR·EMERGENCY 또는 FATAL 오류 | 해소되면 자동 |
| `robot_offline` | LOST·STALE 30초 이상 | 자동 |
| `battery_critical` | 충전 정책의 `critical` 미만이고 충전 중 아님 | 자동 |
| `job_pending` | 게시판 작업이 10분 넘게 미배정 | 자동 |
| `deadlock` | 교착(대기 순환) | 자동 |
| `elevator_stale` / `elevator_fault` / `elevator_attention` | 승강기 상태 끊김 / 장애 / 칸 안 로봇 확인 필요 | 자동 |
| `job_failed` / `deadline_missed` | 작업 실패 / 마감 초과 | 운영자 확인(ack) |
| `fault_loaded` | 컨테이너를 실은 채 로봇 장애 ([장애 재배정](#장애-재배정)) | 운영자 확인(ack) |
| `inventory_mismatch` | PICK·DROP 보고가 기록된 컨테이너 위치와 다름 (보고대로 반영, 컨테이너당 하나) | 운영자 확인(ack) |
| `mission_on_hold` | 미션 작업 실패·취소로 미션 보류 (선행 실패 정책 HOLD) | 운영자 확인(ack) |
| `mission_cleanup_needed` | 미션 취소 뒤 로봇에 실린 컨테이너를 내려놓을 빈 버퍼가 없음 | 운영자 확인(ack) |
| `estop_timeout` | 비상정지 명령(API-065) 뒤 2초 안에 EMERGENCY 보고 없음 | 운영자 확인(ack), 또는 늦게라도 EMERGENCY 보고 |
| `map_sync_failed` | 로봇이 `MAP_SYNC_FAILED` 경고 보고 (맵 번들 내려받기·풀기 실패, FR-U-15) | 경고가 사라지면 자동 |
| `robot_blocked` | 로봇이 장애물·다른 로봇에 60초 넘게 막혀 `BLOCKED` 경고 보고 | 자동 |
| `robot_id_conflict` | 같은 robot_id 두 대 의심: 20초 안에 connection 이 6번 바뀌거나 위치가 A→B→A 로 3번 튐. 60초 동안 배정에서 뺀다 | 자동 (신호가 60초 없으면) |

실시간은 WebSocket `GET /api/v1/events/stream?site=` — 기록된 이벤트를 그대로 흘린다 (`robot.usage` 제외). 알림은 `alert.opened` / `alert.resolved` / `alert.acked` 이벤트로 온다.

## 통계

**통계** 화면 또는 `GET /api/v1/sites/{site}/kpi?from=&to=&bucket=hour|day` (unix 초. 기본은 hour 24시간, day 14일).

`totals`, `buckets[]`, `robots[]` 에 같은 지표가 들어 있다: 완료·실패·취소 수와 성공률, 배정 대기(게시 → 배정)·수행 시간(배정 → 완료) 평균, 상태별 로봇 시간과 가동률(접속 시간 중 수행 비율), 주행 거리, 충전 횟수·시간, 교통·승강기 대기, 교착·정체 수.

- 시스템 작업은 작업 수에서 빼고 `system_jobs` 로 따로 센다.
- 이벤트 보존 기간보다 긴 구간은 집계할 수 없다.

## 외부 연동

**외부 주문**: `POST /api/v1/sites/{site}/jobs` `{commands, auto_assign: true, external_id, priority, not_before, deadline, robot_group}`. 같은 `external_id` 로 다시 요청하면 새로 만들지 않고 기존 작업을 돌려준다 (멱등). 같은 키로 본문이 다르면 409 다 (새 주문이 조용히 사라지지 않게).

**미션 중복 제출**: `POST /api/v1/sites/{site}/missions` 에 `Idempotency-Key` 헤더를 붙이면 같은 키·같은 본문의 재요청은 처음 만든 미션을 돌려준다(10분, 서버 메모리). 같은 키·다른 본문은 409. 미션 요청 화면은 폼마다 키를 붙인다.

**Webhook**: 현장 설정 화면 또는 `/api/v1/webhooks` (GET·POST, `/{id}` PUT·DELETE). 이벤트를 JSON 그대로 POST 한다.

- `kinds` 가 비면 `job.` 과 `alert.` 를 보낸다. `robot.usage` 는 보내지 않는다.
- `secret` 을 주면 `X-FMS-Signature: sha256=<본문의 HMAC-SHA256 hex>` 헤더를 붙인다. 수신 쪽에서 같은 방법으로 계산해 비교한다.
- 2xx 가 아니면 2, 4, 8 … 초(최대 300초) 간격으로 8번까지 다시 보내고 버린다 (`webhook.dropped` 이벤트). 대기열은 `events.db` 에 있어 재시작해도 남는다.
- 같은 이벤트가 두 번 갈 수 있다. 수신 쪽은 이벤트 `id` 로 중복을 거른다.
- 내부 주소로는 보내지 않는다 (SSRF 방지): 루프백·링크 로컬(169.254.169.254 클라우드 메타데이터 포함)·사설 대역 주소를 등록하면 422, 등록 뒤 DNS 가 그런 주소로 풀려도 보내지 않는다. 사내 시스템이 사설 주소에 있으면 `FMS_WEBHOOK_ALLOW_HOSTS`(호스트·주소 쉼표 목록) 또는 `FMS_WEBHOOK_ALLOW_PRIVATE=1`(사설 대역만, 루프백·링크 로컬은 계속 막음).

## 인증

기본은 꺼져 있다. `FMS_AUTH=1` 로 켜면 REST·WebSocket 에 API 키가 필요하다 (`Authorization: Bearer <키>`, WebSocket·이미지는 `?api_key=`).

| 역할 | 할 수 있는 것 |
|---|---|
| `viewer` | 조회 (GET) |
| `operator` | viewer + 운영 조작 (작업·정지·대피·구역·목적지 등) |
| `admin` | operator + API 키·webhook 관리, 현장 삭제 |

- 키는 `{FMS_DATA_ROOT}/auth.json` 에 sha256 해시로만 저장한다. 원문은 발급 응답에서 한 번만 볼 수 있다.
- 켰는데 키가 없으면 시작할 때 admin 키를 만든다. `FMS_ADMIN_KEY` 가 있으면 그 값을 쓰고, 없으면 무작위 키를 서버 로그에 한 번 찍는다.
- 키 관리: 현장 설정 화면 또는 `/api/v1/auth/keys` (GET·POST, `/{name}` DELETE). 마지막 admin 키는 지울 수 없다. `GET /api/v1/auth/me` 는 키 없이도 열려 있다.
- `POST /api/v1/auth/login`은 `FMS_AUTH=1`일 때 아이디·비밀번호를 확인하고, 해시만 저장하는 bearer 액세스 토큰을 발급한다. 토큰은 8시간 유효하며 요청마다 계정의 활성 여부와 현재 역할을 확인한다. `ADMIN`은 admin, `OPERATOR`는 operator, `TRAINER`는 viewer 권한으로 매핑한다.
- 비밀번호를 5회 연속 틀리면 계정을 5분간 잠그며, 잠금 만료 후 다시 로그인할 수 있다. 잠긴 계정·없는 계정·틀린 비밀번호는 같은 401 응답이다 (응답으로 계정 존재가 드러나지 않게). 정상 로그인이나 관리자의 비밀번호 초기화는 실패 횟수와 잠금을 초기화한다.
- 계정 관리는 `FMS_AUTH=1`일 때 admin API 키로 `/api/v1/users` (GET·POST), `/{user_id}` (GET·PATCH·DELETE), `/{user_id}/password` (POST)를 사용한다. 첫 활성 ADMIN도 이 API로 만든다. `Data.sql`에 기본 계정이나 기본 비밀번호는 넣지 않는다.
- 사용자 역할은 스키마에 맞춰 `ADMIN`, `OPERATOR`, `TRAINER`를 쓴다. 비밀번호는 bcrypt cost 12로 저장하며 8자 이상, UTF-8 기준 72바이트 이하여야 한다. 초기화하면 로그인 실패 횟수와 잠금을 지운다.
- 첫 계정은 활성 ADMIN이어야 하며, 계정이 만들어진 뒤에는 활성 ADMIN을 최소 한 명 유지한다. 다른 업무 기록이 외래키로 참조 중인 계정은 삭제할 수 없으며 409를 돌려준다. 이런 계정은 `is_active=false`로 비활성화한다.
- 로그인 화면은 이번 작업 범위에서 제외한다. React `/login` 화면은 보류 상태다.
- 열린 경로: `/`, `/static`, `/health`, `/docs`.
- 로봇은 API 키가 없다. 맵 번들(`.../maps/{map}/bundle`)은 `FMS_ROBOT_TOKEN` 을 정하면 `?token=` 이 맞아야 내려주고(FMS 가 SET_MAP URL 에 붙인다), 정하지 않으면 인증 없이 열어 둔다.
- 웹 UI 는 키를 브라우저 localStorage 에 둔다. 공용 PC 에서는 쓰고 나서 "API 키 바꾸기"로 지운다.
- 브로커(MQTT) 인증은 FMS 소관이 아니다. AMR-simulator `broker/mosquitto.conf` 에서 설정한다. 키를 평문 HTTP 로 보내지 않도록 FMS 앞에 TLS 를 둔다.
