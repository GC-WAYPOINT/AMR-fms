# 지표 집계 (FR-S-13)

[FMS 사용법](../fms_server/README.md) · [실험 시나리오](experiments.md)

기존 `kpi.py`의 기간별 조회에 통행권 대기 비율·겹침 횟수를 추가한다. 실행별 집계는
`run_metrics.py`가 공용 `AppDb`의 기존 `experiment_run`·`experiment_metric`을 사용한다.
DB 스키마, MQTT, 로봇 물리·교통 제어는 변경하지 않는다.

## 기간별 조회

- `GET /api/v1/sites/{site_id}/kpi?from=<epoch>&to=<epoch>&bucket=hour|day`: 기존 응답 유지,
  `totals`·`buckets`·`robots`에 `busy_seconds`, `waiting_seconds`, `online_seconds`, `wait_ratio`,
  `overlaps`, `collisions` 추가. 기존 조회 권한은 유지한다.
- `GET /api/v1/metrics/kpi?site_id=<site>&from=<epoch>&to=<epoch>` (API-090, OPERATOR):
  `throughput_per_h`, `avg_completion_s`, `wait_ratio`, `utilization`, `deadlocks`, `overlaps` 등
  설계서 이름으로 반환한다. 이 FMS의 현장 구분에 맞춰 `site_id`를 명시한다.
- 구간은 UTC epoch 초의 `[from,to)`. 유한한 시각과 `to > from`을 요구한다.

### 산식·호환성

- `wait_ratio = WAITING 시간 / BUSY 시간`. BUSY는 `robot.usage.status=working` 구간,
  WAITING은 `traffic.wait`→`traffic.wait_end` 중 `approach`를 제외한 정지 대기 구간이다.
  로봇별 구간을 합집합으로 만든 뒤 BUSY와 교집합을 취한다. 여러 로봇은 로봇 시간을 합해서 나눈다.
  기간·시간대 경계로 자르고, 종료 이벤트가 없는 대기는 조회 끝까지 계산한다.
- 아직 저장되지 않은 사용량은 `RobotEventRecorder.usage_snapshot()`을 읽는다. 이 조회는
  사용량 기준 시각·거리·이벤트 DB를 수정하지 않는다. 이후 flush된 사용량과 중복해 더하지 않는다.
- BUSY가 0이면 `wait_ratio=null`. 관측 시간은 `online_seconds`, BUSY는 `busy_seconds`로 함께 제공한다.
- 기존 `traffic_wait_total/avg/waits`는 **해당 구간에서 종료된 대기 사건** 기준을 유지한다.
  따라서 기간 경계 또는 겹친 대기 기록이 있으면 `waiting_seconds`와 다를 수 있다.
- `OVERLAP` 이벤트 1행을 새 겹침 사건 1회로 센다. 지속 겹침의 중복 억제는 FR-S-12가 담당한다.
  현장 합계는 쌍을 1회, 로봇별 값은 그 로봇이 참여한 사건 수다. 로봇별 값을 합쳐 현장 합계로 쓰지 않는다.
- `collisions`는 `robot.error(error_type=COLLISION)` 보고 수다. 점유 원 겹침과 물리 충돌을 구분한다.
- 기존 `traffic.deadlock`만 교착 횟수에 사용한다. 함께 기록되는 `DEADLOCK_DETECTED`를 다시 더하지 않는다.
- `throughput_per_h = 일반 작업 성공 수 × 3600 / 조회 초`.
- `avg_completion_s`는 성공 작업의 **생성→완료**, 기존 `duration_avg`는 **배정→완료**다.
  작업 원본이 삭제되어 전체 성공 표본의 생성 시각을 확인할 수 없으면 평균은 null이다.
- 기존 `utilization`은 기존 응답에서 그대로 유지한다. API-090·실행별 지표의 가동률은
  같은 기간으로 자른 BUSY/관측 온라인 시간이다. 오프라인은 분모에서 제외한다.

## 실행별 조회·저장 (ADMIN)

실행 등록·진행률·중지(API-134~137, FR-A-19 #46)는 다른 담당 영역이다. 이 기능은 실행을 생성하거나
상태를 바꾸지 않는다. 등록되지 않은 실행은 404다. 실행 등록 API가 아직 없는 main에서는 자동 러너
종료→저장까지 연결되지 않으며, 아래 인터페이스를 #46에서 호출해야 한다.

| 요청 | 동작 |
|---|---|
| `POST /api/v1/experiments/runs/{run_id}/metrics/preview` | 저장하지 않고 계산. 실행 중에도 사용 가능 |
| `POST /api/v1/experiments/runs/{run_id}/metrics` | 종료된 실행의 지표를 기존 TB-21에 원자적으로 upsert |
| `GET /api/v1/experiments/runs/{run_id}/metrics` | 이미 저장된 값만 조회. 없는 저장본은 빈 metrics |

POST 본문:

```json
{"site_id":"hq","robot_ids":["AMR-001","AMR-002"]}
```

- 현장·로봇 목록은 러너가 격리 실행에 사용한 실제 값을 전달한다. 로봇 목록은 중복 없이
  시나리오의 전체 로봇 수와 같아야 한다. 시각은 `experiment_run.started_at/finished_at`,
  맵은 `experiment_scenario.map_id`에서 읽는다. 호출자가 조회 시각을 바꿀 수 없다.
- 일반 작업은 `mission.run_id`→`mission_job` 또는 공식 러너의 `external_id=run_id-…`로 연결한다.
  접두어가 중첩되면 등록된 실행 ID 중 가장 긴 것을 사용한다. 시스템 작업은 작업 성공 수에서 제외한다.
  같은 로봇의 실행 구간 내 시스템 작업도 대기/BUSY 시간에는 포함한다.
- 맵 증거는 `resolved_steps`, 단일 맵 교통 스냅샷, 배정 이벤트의 `map_id/map_ids` 순서로 읽는다.
  새 배정 이벤트는 ZONE/NONE처럼 교통 스냅샷이 없는 경우에도 맵을 남긴다. 과거 배정 작업에
  이 증거가 모두 없으면 현재 location·로봇 배정을 추정하지 않고 409로 거부한다.
- 동일 맵의 실행 구간 중첩, 대상 로봇의 실행 밖 일반 작업, 실행 작업의 맵·로봇 불일치는 409다.
  다층 실행은 지원하지 않는다. 로봇 사용량에는 run_id가 없으므로 공유 현장·로봇을 추정해서 나누지 않는다.
- 이벤트는 현장·로봇·작업 및 명시된 맵으로 제한한다. 다른 로봇과의 겹침은 실행 내부 겹침 합계에서 제외한다.
- DONE/FAILED/INVALID만 저장한다. 계산 중 실행 상태·시각이 바뀌면 저장하지 않는다.
- 재저장은 같은 키를 덮어쓰며 누적하지 않는다. 정의 불가(null) 지표는 NOT NULL인 TB-21에 저장하지 않는다.
  다른 모듈의 지표 키는 보존한다. 0과 미측정을 구분한다.
- 이벤트 보존 기간 밖의 실행은 재집계를 거부하며 저장된 값을 조회한다. purge된 기록으로 기존 결과를
  0으로 덮어쓰지 않는다. 저장 시 범위·계산값을 `kpi.run_saved` 이벤트로 남긴다.

## #46 연결 시 확인 필요

1. `started_at/finished_at`을 **측정 구간**으로 정의하고 warmup·drain 포함 여부를 러너와 통일한다.
   이 집계기는 YAML warmup을 임의로 한 번 더 빼지 않는다.
2. 격리 FMS와 관제 FMS의 DB가 다르면 실행 행만 관제에 등록해서는 격리 이벤트가 보이지 않는다.
   지표 계산은 이벤트·작업 원본이 있는 격리 FMS에서 하고, 관제 전달은 실행 관리 담당과 연결한다.
3. 미션 요청 API의 run_id 전달은 미션 담당과 연결한다. 현재 jobs 방식 러너의 external_id 경로는 지원한다.
4. FR-U-16 지표 화면·시계열·직전 기간 대비 표시, 실험 결과 비교 화면은 각 담당 task 범위다.

## 검증

자동 시험은 `test_kpi.py`, `test_kpi_intervals.py`, `test_run_metrics.py`, `test_metric_auth.py`를 사용한다.
열린 대기, 두 로봇의 시간 합산, 기간 경계, 접근 주행 제외, 중복 구간, 원 겹침/충돌 구분,
실행 혼입 거부, 재저장·재열기, 0 분모, 보존 기간, 상태 변경 경쟁, HTTP 권한을 확인한다.

### 공식 주행 확인 (2026-12-06)

- 구현 커밋 `fd5452d`, 공식 AMR-simulator `05dec6a` 원본. hall 맵 버전 `4103d4f60922`,
  AMR-108·109. 시험 소스와 실행 소스의 해시는 동일하다.
- 실제 주행 J0043~J0046 모두 성공. BUSY 264.8179초, 정지 대기 84.0512초,
  `wait_ratio=0.317393`. 대기 중 preview도 `waiting_seconds=7.6028`, `wait_ratio=0.104315`로 확인했다.
- 주행 실행의 겹침·충돌 보고 0건, 교착 사건 1건. 별도 정지 초기 조건의 AMR-109·110 실행은
  겹침 1건·충돌 보고 0건이며 주행 실행과 분리 저장했다. 두 실행의 physics 표본 7,840/697개에서
  물리 충돌·FATAL 0건이다. 추가 로봇은 종료·등록 제거했고 주 로봇은 유휴, 잔여 예약은 없다.
- preview→저장→재저장 결과 일치, 서버 재시작 뒤 저장값 보존을 확인했다.
- 실행 등록 API가 없는 상태라 격리 검증 DB의 실행 행만 fixture로 등록했다. 러너 자동 등록·종료→저장
  전체 연동을 시험한 결과가 아니다. 단일 맵의 소수 로봇 관측으로 성능 개선이나 대규모 운용을 주장하지 않는다.
- 최초 주행 검증은 단일 맵 작업의 빈 `resolved_steps` 거부를 발견해 중단했다. 기존 작업으로 복귀시키고
  INVALID 실행으로 보존한 뒤, 교통 스냅샷·배정 이벤트의 맵 증거를 보완해 위 주행을 다시 확인했다.

### 전체 회귀 시험

- 기존 823개에서 새 시험 33개를 추가해 **856 passed**, 실패·error·skip 0건이다.
  같은 커밋 `fd5452d`의 두 네이티브 형제 체크아웃에서 A 444개/B 412개를 실행했고,
  전체 수집 명단과 대조해 누락·중복 0건을 확인했다. 두 체크아웃은 시험 전후 clean이며 소스 해시가 같다.
- 공통 소스 해시(SHA-256): `9cdbc5a664c6c88ded6955b9bac231c4bc70928391cb9f8193a48182501b35fa`.
  A 1030.74초, B 1060.68초. 이후 변경은 검증 결과·API 표기 문서뿐이다.
- 최초 동시 실행의 기존 `test_battery_remaining_uses_recent_observed_drain`은 실시간 요청 지연으로
  허용 오차를 벗어났다. 수정 전 `84fb8dc`에서도 같은 실패를 재현했다. 기대값·운영 코드는 바꾸지 않았고,
  B 종료 후 A 전체를 단독 재실행해 444개 모두 통과했다. 실패·중단 로그는 별도로 보존했다.
- 기존 OpenTelemetry·Starlette 사용 중단 예고와 Torch/sklearn 학습·직렬화 경고는 남아 있다.
  프런트엔드·의존성·DB 스키마·MQTT·교통 제어·시뮬레이터 소스는 이번 작업에서 변경하지 않았다.

## v0.7.1 main 통합

서버의 겹침 감지는 main의 단일 Fleet 리스너(`overlap.py`)를 사용한다. 지표는 이전 `OVERLAP`과
새 `traffic.overlap` 시작 사건을 읽고 `traffic.overlap_end`는 제외한다. 실행 맵 필터는 이전 `map_id`와
새 `map_uid` 양식을 모두 확인한다. ZONE 회피는 main의 경로를 유지하고 예약·로드맵 회피는 기존
정지 ACK 절차와 분리했다. 이전 856개 시험과 fd5452d 주행 수치는 통합 전 기록이다.

## v0.7.1 통합 최종 검증

main `2aa648c`를 합친 구현 `a91791a`에서 전체 pytest **884 passed**, 실패·error·skip 0건이다.
두 깨끗한 Linux 체크아웃을 독립 실행했다(A 450개/1015.82초, B 434개/1159.35초).
수집 명단과 JUnit을 대조해 누락·중복 0건, 시험 전후 clean 및 양쪽 소스 해시 일치를 확인했다.
해시: `4a2bbd162133df3a638c97ac9309fcb06f7924ab498eff40672aff737eb7da1e`. 이후 변경은 검증 문서뿐이다.
기존 Starlette/httpx·OpenTelemetry 및 AI 라이브러리 경고는 남아 있다.

첫 통합 시험에서 작업 상세의 배정 근거가 이전 시험 기록과 섞여 실패했다. 변경 전 main `2aa648c`에서도
배정 전략→작업 상세 순서로 같은 실패를 재현했다. `a91791a`는 해당 시험의 업무 DB를 임시 AppDb로
격리·복원할 뿐 API 동작이나 기존 assert를 바꾸지 않는다. 같은 순서의 8개 시험이 통과한 뒤 위 전체를
다시 실행했다. 주행을 검증한 `72c7ec5`와 이 커밋 사이의 서버 구현은 동일하다(시험 fixture와 문서만 변경).

같은 구현과 공식 C++ 로봇으로 hall(38노드·38엣지·single_occupancy 7개, 버전 `4103d4f60922`)의
AMR-108·109 주행 J0047~J0050을 실행해 4/4 성공했다. 주행 실행은
`fr-s13-waiting-1796563602742643950`이며 BUSY 278.9465초·정지 대기 91.0042초·비율 0.326242,
평균 완료 71.9980초·처리량 71.2093/h·교착 1건·겹침/충돌 0건이다.
대기 중 preview에서도 대기 7.5023초·BUSY 74.9323초·비율 0.100121을 관측했다.

별도 실행 `fr-s13-overlap-1796563805900756445`은 AMR-109·110의 차체가 분리된 정지 초기 조건에서
`traffic.overlap` 1건(거리 0.698m < 반지름 합 0.860m), 충돌 0건을 저장했다.
BUSY 0의 비율은 미측정이며 0으로 저장하지 않는다. 두 실행의 physics 표본 8,065/1,211개에서
물리 충돌·FATAL은 0건이다. 재저장 및 서버 재시작 후 저장값 일치, 추가 로봇 종료·등록 제거와
잔여 예약 없음도 확인했다. 단회 관측으로 성능 향상이나 일반적인 다중 로봇 안전성을 보장하지 않는다.

검증 당시 시뮬레이터는 공식 `05dec6a`였다. 이후 공식 v0.7.1 `50f621d`로 fast-forward했으며
`robot/` 트리 `214bad23802ea646593d1afb34a38cdfcaf9d4b0`는 동일하다. 시뮬레이터 구현은 수정하지 않았다.
최신 러너를 통한 실행 수명 주기 자동 연동은 검증하지 않았다. #46이 없어 실행 행만 격리 DB에
fixture로 등록했으며 #65는 In progress를 유지한다.

React는 npm ci·빌드, frontend Node 2개·기존 순수 편집 Node 1개를 통과했다. 인증을 켠 별도 8002
FMS에서 실제 ADMIN 로그인·노드 드래그·연결성 검사·용량 저장·MANUAL 출처를 확인하고 원본을 복원했다.
브라우저 pageerror는 0건이며 주행 서버(8001)는 그대로 유지했다.
