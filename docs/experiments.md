# 실험 시나리오 (FR-A-18)

등록된 실행의 KPI 조회·저장(FR-S-13)은 [지표 집계](kpi.md)를 따른다. 실행 등록·진행률·중지 API는 FR-A-19 #46 범위다.

[프로젝트 시작 안내](../README.md) · [FMS](../fms_server/README.md) · [운영 제어](operations.md)

실험 러너가 읽는 YAML 시나리오(설계서 FL-05)를 FMS 에 검증·저장한다. 저장소는 업무 DB `fms.db` 의 `experiment_scenario`(TB-19, `sql/Data.sql`)이고, YAML 원문과 sha256 을 그대로 둔다. 코드: `fms_server/experiments.py`(검증·저장), `fms_server/api/experiments.py`(REST).

- 관리자 화면(SC-A12): `/react/#/admin/experiments/scenarios` (`frontend/src/ScenariosPage.jsx`). 목록, 폼 ↔ YAML 양방향 동기(폼을 고치면 YAML 을 다시 써서 주석이 사라진다), 검증(오류 줄 번호), 저장·삭제, 실행 명령 복사. 장애 주입 계획(`faults`)은 YAML 에서만 고친다.
- 실행: AMR-simulator `experiments/runner.py` (SIM-12). 시나리오 파일 또는 이 FMS 에 저장한 이름을 받아 seed 마다 격리 브로커·FMS·로봇으로 돌리고, AI 데이터셋 입력 계약대로 실행 폴더(`meta.json`·`mqtt.jsonl.gz`·`state.jsonl`·`events.jsonl`·`faults.jsonl`·`summary.json` …)를 남긴다. 키별 구현 범위(미션은 미션 요청 API 전까지 게시판 작업으로 대신, `allocator`·`ai` 는 기록만)는 러너 머리말에 있다. `--upload` 는 `gs://$WAYPOINT_BUCKET/raw/{run_id}/` 로 올린다 (FR-S-17 · AIS-03, `experiments/upload_run.py`).

## API (권한 ADMIN)

| API | 경로 | 동작 |
|---|---|---|
| API-130 | `GET /api/v1/experiments/scenarios[?name=]` | 목록 `{items[]}` (최근 수정순). `name` 이 있으면 그 시나리오만 |
| API-130 | `GET /api/v1/experiments/scenarios/{id}` | 상세 |
| API-131 | `POST /api/v1/experiments/scenarios {yaml, name?}` | 검증 후 저장, 201 |
| API-132 | `PUT /api/v1/experiments/scenarios/{id} {yaml, name?}` | 검증 후 교체, 200 |
| API-133 | `DELETE /api/v1/experiments/scenarios/{id}` | 204. 실행 기록(`experiment_run`)·튜닝이 참조하면 409 `ERR-4003` |
| API-139 | `POST /api/v1/experiments/scenarios/validate {yaml}` | 저장 없이 검증. 200 `{valid, summary, warnings, run_command}` |

- 항목: `scenario_id, name, map_id, cond, robot_count, duration_sec, seeds, yaml, sha256, created_by, created_at, updated_at, run_command`.
- `run_command` 는 화면의 [실행 명령 복사] 용 `.venv/bin/python experiments/runner.py run --scenario <name> --seed <첫 seed> --fms <FMS_PUBLIC_URL>` 이다 (AMR-simulator 리포 루트에서 실행).
- 오류: YAML 422 `{code: "ERR-2008", detail: "3번째 줄: robots 는 1~50 이어야 한다 …", errors: [{line, field, reason}]}` (MSG-111, 모든 오류를 한 번에), 없음 404 `ERR-3008`, 이름 중복 409 `ERR-3007`. 요청에 `name` 을 주면 YAML 의 `name` 과 같아야 한다.
- 저장·삭제는 이벤트 `experiment.scenario_saved` / `experiment.scenario_deleted` 로 남는다.

## YAML 스키마

```yaml
name: cond4-r10            # 필수. 영문·숫자로 시작, 50자 이하 (영문·숫자·_ . -), 유일
site_id: hq                # 선택. 맵 이름이 여러 현장에 있으면 필수
map_id: floor-1            # 필수. 맵 UUID 또는 표시 이름 — 저장 열 map_id 에는 찾은 UUID
cond: 4                    # 선택. 1~5 · DATA · TUNE. 없으면 이름에서: cond4-… → 4, data-… → DATA, tune-… → TUNE
robots: 10                 # 필수. 1~50
duration_sec: 900          # 필수. 60~86400
warmup_sec: 60             # 선택. 0 ~ duration_sec-1
seeds: [901, 902, 903]     # 필수. 0~2^31-1 정수, 1~100개, 중복 없음 (정수 하나도 됨)
allocator: COST            # GREEDY · COST · OPT
traffic_control: RESERVATION   # NONE · ZONE · RESERVATION
ai: {congestion: true, battery: true}   # 키: congestion · battery · anomaly (true/false)
inventory: inv-floor1-a.csv             # 초기 재고 CSV 파일 이름 (FL-11, 파일 존재는 러너가 본다)
missions:
  arrival: poisson                      # poisson · uniform · fixed
  rate_per_hour: 60                     # 0.1~10000
  mix: {SUPPLY: 0.5, RETRIEVE: 0.25, RETURN: 0.15, EXCHANGE: 0.1}   # 합 1 (±0.01)
  stations: [S1, S2, S3, S4, S5]        # location 이름
  priority_dist: [0.1, 0.2, 0.4, 0.2, 0.1]   # 5개, 합 1
  due_sec: [300, 900]                   # 0 < 최소 ≤ 최대
robot: {speed_noise_pct: 5, dynamic_obstacles: false, path_refine: false}  # speed_noise(비율 0~0.5)도 받는다
faults:                                 # 장애 주입 계획 (FR-A-22)
  - {at_sec: 120, robot: AMR-003, fault: SPEED_DEGRADE, duration_sec: 60, params: {factor: 0.6}}
```

- 모르는 키는 오류다 (오타 방지). `description` 은 자유 설명으로 받는다.
- `fault`: `SPEED_DEGRADE · BATTERY_DRAIN · POSE_NOISE · STALL · FATAL` (로봇 INJECT_FAULT, AMR-simulator README). `at_sec` 는 0 ~ `duration_sec`.
- 맵 확인은 현장 레지스트리에서 한다. 맵 존재만 보고 버전·location(`stations`) 존재는 보지 않는다.
