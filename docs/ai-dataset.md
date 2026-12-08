# AI 데이터 정제

`ai/dataset.py`는 `runs/{run_id}/`의 `meta.json`, `events.jsonl`, `state.jsonl`을 읽어 특징 생성 전에 공통 정제를 수행한다.
특징 생성·seed 분할·parquet 저장은 후속 단계이며 이 모듈의 범위가 아니다.

## 정제 규칙

- `meta.valid=false` 또는 `cpu_max > 90`인 운행은 전체를 제외한다.
- `started_at + warmup_s` 이전 행은 워밍업으로 제외한다. `warmup_s`가 없으면 60초다.
- 이벤트는 `ts`, State는 러너 수신 시각인 `recv_ts`로 안정 정렬한다.
- State의 `robot_id`, `header_id`, `x`, `y`를 검사하고 맵 밖 좌표와 로봇별 `header_id` 역행 행을 제외한다.
- 필수 필드 결측, 잘못된 JSON·숫자, 워밍업 등 제외 행은 `PreprocessedRun.rejected`에 원본과 이유를 보존한다. 필수 필드 결측만 보려면 `PreprocessedRun.missing`을 사용한다.

맵 범위는 `preprocess_run(..., bounds=MapBounds(...))`로 넘기거나 `meta.json`의 `map_bounds`에
`{min_x, min_y, max_x, max_y}` 형식으로 기록한다. 범위를 제공하지 않으면 좌표의 유한성만 검사한다.

```python
from ai.dataset import MapBounds, preprocess_run

run = preprocess_run(
    "runs/20261210-2210-c4-n10-crowded-s101",
    bounds=MapBounds(0.0, 0.0, 50.0, 40.0),
)
print(len(run.events), len(run.states), len(run.rejected))
```

## 배터리 특징

`extract_battery_features(run)`은 `job.assigned`의 배정 시점 스냅샷과 그 시각 이전 State만 사용해
`soc_now`, `plan_dist_m`, `drain_rate_5m`, 액션·존·층 특징을 만든다. `job.success` 시점의
State 잔량을 `soc_end` 라벨로 붙이며 실패·취소·미완료 작업과 필수 특징 결측은 결과의
`rejected`에 분리한다. 최근 5분 소모율에서는 `charging=true` 구간을 제외한다.

## seed 분할과 등록

`plan_seed_splits()`는 같은 seed의 모든 운행을 같은 split에 두고 평가 seed 901~903을 학습
manifest에서 제외한다. 검증 seed를 지정하지 않으면 seed가 둘 이상일 때 가장 큰 학습용 seed를
검증으로 사용한다. `register_dataset()`은 생성 파일별 SHA-256, 포함·제외 운행, 특징 버전과
생성 커밋을 `manifest.json`에 기록한다. `check_dataset()`은 평가 seed 누출, run 중복, 경로와
파일 변조 및 전체 manifest 해시를 다시 검증한다.

## 혼잡·이상 특징

- `extract_congestion_features()`는 `job.assigned.data.snapshot.zones`에 기록된 배정 순간 값만 읽고,
  같은 작업·존의 `traffic.wait_end.seconds` 합을 라벨로 붙인다 (대기열에서 자리를 옮길 때마다 대기 구간이 따로 기록되므로 모두 더한다). 실패·취소 작업과 필수 스냅샷 결측은 분리한다.
- `extract_anomaly_features()`는 State를 로봇별 10초 창(기본 1초 이동)으로 묶어 속도·이동량·허가·대기·
  배터리 기울기·위치 튐·위치 점수·수신 공백을 계산한다. 전달된 `faults.jsonl` 행과 창이 겹치면
  `is_fault`와 `fault_type`을 붙인다. 배터리 기울기는 같은 시각·상태 로봇 평균을 뺀 값이다.
