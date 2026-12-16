# AI 학습·평가·운영 추론

[개발 구조](architecture.md) · [데이터 정제](ai-dataset.md) · [FMS API](../fms_server/README.md)

FMS의 AI 기능은 정체 대기시간, 작업 후 배터리, 운행 이상 점수를 예측한다. 모델이 없거나 입력·추론 오류, NaN, 제한 시간 초과가 발생하면 `AIAdapter`가 규칙값을 반환한다. AI는 후보 순위와 알림에만 사용하며 점유 존 진입 허가, 맵 버전 검사, 로봇 상태 검사 같은 안전 규칙은 바꾸지 않는다.

## 준비

리포 루트에서 별도 가상환경에 AI 의존성을 설치한다.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt -r ai/requirements.txt
```

운행 원본은 같은 seed의 `meta.json`, `events.jsonl`, `state.jsonl`을 한 폴더에 둔다. 학습과 검증 seed는 겹치면 안 된다.

```bash
PYTHONPATH=. .venv/bin/python -m ai.dataset \
  --runs runs/seed-101 runs/seed-102 runs/seed-201 \
  --out datasets/v1
PYTHONPATH=. .venv/bin/python -m ai.dataset --check datasets/v1
```

결과는 `congestion.parquet`, `battery.parquet`, `anomaly.parquet`, `rejected.json`, `manifest.json`이다. 정제·분할 계약은 [데이터 정제](ai-dataset.md)를 따른다.

## 학습과 평가

표 형식 세 모델은 공통 `model.joblib`과 `model_card.json`을 만든다.
배터리 모델은 실제 LightGBM과 MLP를 같은 검증 seed에서 비교하고 MAE가 낮은 후보를 저장한다.
두 후보 점수와 선택 알고리즘은 모델 카드의 `candidate_val_mae`, `selected_algorithm`에 남는다.

```bash
PYTHONPATH=. .venv/bin/python -m ai.train_congestion \
  --data datasets/v1 --out models/congestion/floor-1-v1 --map floor-1
PYTHONPATH=. .venv/bin/python -m ai.train_battery \
  --data datasets/v1 --out models/battery/site-v1
PYTHONPATH=. .venv/bin/python -m ai.train_anomaly \
  --data datasets/v1 --out models/anomaly/site-v1
```

시계열 비교는 같은 15스텝 입력과 split으로 실제 LSTM과 T-GCN을 각각 학습한다.
두 모델은 TorchScript `model.pt`와 모델 카드를 만들고, 검증 MAE가 낮은 후보를
`comparison.json`에 추천한다. 비교 결과만으로 운영 모델을 자동 활성화하지 않는다.

```bash
PYTHONPATH=. .venv/bin/python -m ai.compare_temporal \
  --data datasets/v1 --map floor-1 --out models/temporal/floor-1-v1 \
  --window 15 --hidden 32 --epochs 50 --patience 5 --seed 101
```

이상 탐지는 최신 설계의 MLP Autoencoder를 운영 기본으로 유지한다. 구 설계 비교용
LSTM-Autoencoder는 정상 시계열만 학습하고 정상 검증 창의 FPR 5% 상한으로 임계치를 정한다.
산출물은 `model.pt`, `model_card.json`, `eval.csv`이며 자동 채택하지 않는다.

```bash
PYTHONPATH=. .venv/bin/python -m ai.train_anomaly_lstm \
  --data datasets/v1 --out models/anomaly/lstm-ae-v1 \
  --windows 6 --hidden 32 --epochs 50 --patience 5
```

조건 ③·④의 트래픽 제어 로그가 쌓이면 baseline 데이터와 합쳐 v2를 만든다.
제어 로그로 표시되지 않은 데이터는 거부하며, 선택한 v1을 주면 같은 검증 split의
MAE를 비교해 `replace_recommended`만 기록한다. 비교용 v1은 같은 맵의 혼잡 모델이어야
하며, 비교한 v1 버전과 검증 run 목록도 기록한다. 새 모델은 여전히 `accepted=false`다.

```bash
PYTHONPATH=. .venv/bin/python -m ai.retrain_congestion \
  --base datasets/baseline-v1 --controlled datasets/traffic-v2 \
  --map floor-1 --v1-model models/congestion/floor-1-v1 \
  --out models/congestion/floor-1-v2
```

별도 검증 seed로 평가한다. 합격 기준을 만족한 모델만 카드의 `accepted`가 `true`가 된다.

```bash
PYTHONPATH=. .venv/bin/python -m ai.evaluate \
  models/congestion/floor-1-v1 --data datasets/eval-v1
PYTHONPATH=. .venv/bin/python -m ai.export_onnx \
  models/congestion/floor-1-v1
```

ONNX 내보내기는 표 형식 `model.joblib`뿐 아니라 LSTM·T-GCN·LSTM-AE `model.pt`도 지원한다. `model.onnx`, SHA-256, 입출력 계약을 만들고 ONNX Runtime 결과가 원본 모델과 허용 오차 안에서 같은지 확인한다. `deploy/ai/upload_model.sh`는 평가가 끝난 `accepted=true` 모델의 ONNX 파일·해시·계약이 서로 일치할 때만 GCS로 올린다.

조건 ①~⑤와 2·5·10·20대 실험 결과는 seed별 `rule`/`ai` 행을 JSONL 또는 CSV로 모은 뒤 자동 보고서로 만든다.

```bash
PYTHONPATH=. .venv/bin/python -m ai.experiment_report \
  --input experiments/metrics.jsonl --out experiments/report
```

조합 누락과 대응 seed 부재는 오류로 중단한다. 결과는 `summary.json`, `report.md`, 지표별 SVG이며 표에는 평균±표준편차와 대응표본 검정 p값이 포함된다.

## 관리자 React 화면

ADMIN 계정으로 `/react/`에 로그인하면 상단의 **AI 관리** 메뉴에서 다음 화면을 사용할 수 있다.

- `#/ai/policy`: 현장을 골라 현재 배정 가중치를 편집하거나 튜닝 샘플 JSON으로 추천값을 계산·적용한다.
- `#/ai/models`: 종류·맵별 모델 성능 이력, 데이터셋, 하이퍼파라미터, 지표와 학습 곡선을 비교하고 채택된 joblib 모델을 활성화하거나 이전 버전으로 롤백한다.
- `#/ai/training`: 학습 실행 진행률과 결과를 조회하고, 1시간 이상 보고가 없는 실행을 정리한다.
- `#/ai/datasets`: manifest의 원천 실행·seed 분할과 테이블별 샘플·특징 목록을 조회한다.
- `#/experiments/compare`: 위 명령으로 생성한 `summary.json`을 선택해 조건·로봇 수별 평균±표준편차, 대응표본 p값과 비교 그래프를 확인한다. 파일은 브라우저에서만 읽으며 서버에 업로드하지 않는다.

기존 실시간 맵은 혼잡 예측 레이어를 기본으로 표시한다. 점유 존 진입점의 원은 예상 대기 강도에 따라 커지고, 라벨에는 예상 대기시간이 표시된다. 로봇 상세의 **남은 주행**은 최근 비충전 방전률을 우선 사용하며 자료가 부족하면 진행 중 작업의 AI 예측값을 사용한다.

## 운영 반영

서버 시작 시 `models/{kind}/{name}`을 검색하고, 채택된 최신 `model.joblib`을 종류·맵별로 활성화한다.
`model.pt` 시계열 후보도 성능 이력과 비교 API에는 등록되지만 현재 FMS 스냅샷 추론에는 활성화할 수 없다.
카드만 있고 두 모델 파일이 모두 없는 불완전한 폴더는 무시한다. 활성화와 롤백 도중 모델 로드가 실패하면 이전 활성 상태로 되돌린다.

- 정체 모델: 맵별 점유 존 예상 대기를 후보 비용에 더한다.
- 배터리 모델: 예상 작업 후 충전량이 `min_job_charge`보다 낮은 후보를 제외한다.
- 이상 모델: 최근 6개 10초 창을 평가하고 3회 연속 임계 초과 시 알림을 연다.
- 정체·배터리 예측 실패: 거리·대기열·소모율 규칙값을 사용한다.
- 활성 모델 파일이 손상·삭제돼 적재에 실패하면 그 모델만 빼고 규칙값을 쓴다. FMS 기동은 계속되고 `GET /api/v1/ai/status` 의 `load_failures` 에 남는다.
- 이상 모델이 없거나 창이 짧음: 정지 규칙을 사용한다.

주요 환경변수:

| 변수 | 기본값 | 의미 |
|---|---:|---|
| `FMS_AI_DIR` | `models` | 모델 레지스트리 루트 |
| `FMS_AI_DATASET_DIR` | `datasets` | 데이터셋 카탈로그 루트 |
| `FMS_AI_TIMEOUT_MS` | `100` | 한 번의 추론 제한 시간(ms) |
| `FMS_AI_BREAKER_AFTER` | `3` | 60초 안에 제한 시간 초과가 이 횟수면 60초 동안 규칙값만 쓴다 (한 번 튄 지연으로 AI 가 꺼지지 않게) |
| `FMS_AI_ANOMALY` | `1` | 이상 탐지 주기 실행 여부 |

주요 API:

| 경로 | 역할 |
|---|---|
| `GET /api/v1/ai/status` | 활성 모델, 호출·대체 횟수, 차단기 상태 |
| `GET /api/v1/ai/models` | 모델 카드와 활성 상태 |
| `GET /api/v1/ai/models/compare` | 버전별 데이터셋·파라미터·지표·학습 곡선 비교 |
| `POST /api/v1/ai/models/reload` | 디스크 재검색과 원자적 재로드 |
| `POST /api/v1/ai/models/activate` | 채택 모델 활성화 |
| `POST /api/v1/ai/models/rollback` | 이전 채택 모델로 롤백 |
| `GET /api/v1/ai/datasets` | 데이터셋 manifest 목록 |
| `GET /api/v1/ai/training-runs` | sqlite 학습 실행 기록 |
| `POST /api/v1/ai/training-runs/cleanup` | 진행 보고가 멈춘 실행 실패 처리 (`preempted` 제외) |
| `POST /api/v1/ai/predict/wait` | 정체 예측/규칙 대체 확인 |
| `POST /api/v1/ai/predict/battery` | 작업 후 배터리 예측/규칙 대체 확인 |
| `GET /api/v1/ai/sites/{site}/maps/{map}/congestion-heatmap` | 게이트 좌표별 예상 대기시간·히트맵 강도 |
| `GET /api/v1/ai/sites/{site}/battery-remaining` | 로봇별 작업 수락 기준까지 남은 주행시간 |
| `GET/PUT /api/v1/ai/sites/{site}/assignment-policy` | 현재 배정 가중치 조회·추천값 적용 |
| `POST /api/v1/ai/sites/{site}/assignment-policy/tune` | 튜닝 seed 후보 결과로 가중치 자동 탐색 |
| `GET /api/v1/ai/sites/{site}/anomalies` | 이상 탐지 알림 목록 |

## 장애 확인

`ai.fallback` 이벤트의 `reason`은 `no_model`, `error`, `nan`, `timeout` 중 하나다. 같은 종류·이유는 분당 한 번만 기록한다. 제한 시간을 넘긴 모델은 60초 동안 차단하고 그동안 규칙값을 쓴다. 모델을 다시 로드하면 차단기가 초기화된다.

```bash
curl http://localhost:8000/api/v1/ai/status
curl -X POST http://localhost:8000/api/v1/ai/models/reload
```
