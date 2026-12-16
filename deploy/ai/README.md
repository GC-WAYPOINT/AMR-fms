# AI 학습 Spot VM

이 폴더는 GCP Spot VM에서 학습 컨테이너를 실행하고 선점 뒤 epoch 체크포인트로 재개하기 위한 파일이다.
실제 클라우드 생성 명령은 자동으로 실행되지 않는다.

1. `deploy/ai/Dockerfile`을 빌드해 Artifact Registry에 올린다.
2. 데이터셋을 `gs://버킷/datasets/`에 두고 서비스 계정에는 해당 버킷과 이미지 읽기·쓰기만 허용한다.
3. `PROJECT_ID`, `ZONE`, `BUCKET`, `IMAGE_URI`, `TRAIN_CMD`를 지정한 뒤 `create_spot_vm.sh`를 실행한다.
   VM은 Ubuntu 24.04로 만들며 시작 스크립트가 Docker와 Google Cloud CLI를 확인해 없으면 설치한다.
4. 시작 스크립트는 체크포인트를 내려받아 컨테이너를 `AMR_RESUME=1`로 실행하고, 학습 중에는 체크포인트를
   `SYNC_SEC`(기본 60)초마다 `gs://버킷/checkpoints`에 올린다. 끝나면 결과를 올리고 VM을 끈다.
   실패해도 끈다(비용 방지). 원인을 보려면 `KEEP_ON_FAILURE=true`로 만든다.
5. Spot 선점 시 VM은 **중지(STOP)**된다(디스크 유지). `gcloud compute instances start <이름>`으로 다시 켜면
   시작 스크립트가 같은 학습 명령을 다시 돌리고, 학습 스크립트가 마지막 체크포인트 다음 epoch부터 잇는다.
   shutdown 스크립트도 선점 통지 때 체크포인트를 한 번 더 올린다.
6. 같은 이미지·명령으로 이미 끝난 학습이면 시작 스크립트가 다시 돌리지 않고 VM을 끈다(`output/.done-<해시>`).

학습 스크립트(`ai.train_congestion_temporal` LSTM·T-GCN, `ai.train_anomaly_lstm` LSTM-AE)는 `ai/resumable.py`의
`fit_epochs`로 매 epoch 끝에 체크포인트(모델·옵티마이저·최고 상태·RNG)를 남긴다. `--checkpoint-dir`(기본:
환경변수 `CHECKPOINT_DIR`)를 주면 저장하고, `--resume`(기본: `AMR_RESUME=1`)이면 이어서 학습한다.
데이터셋 해시·하이퍼파라미터가 다른 실행의 체크포인트로는 잇지 않고, `--resume` 없이 기존 체크포인트를
덮어쓰지도 않는다. 조기 종료로 끝난 실행은 다시 학습하지 않고 결과만 만든다. LightGBM·MLP(AI-2)는
epoch 학습이 아니라 몇 분 안에 끝나 처음부터 다시 돈다.

로컬에서 재개 확인:

```bash
# AMR-fms 리포 루트
CHECKPOINT_DIR=/tmp/ck .venv/bin/python -m ai.train_anomaly_lstm --data datasets/v1 --out /tmp/m1   # 도중에 Ctrl-C
CHECKPOINT_DIR=/tmp/ck .venv/bin/python -m ai.train_anomaly_lstm --data datasets/v1 --out /tmp/m1 --resume
```

평가에서 `accepted=true`가 된 joblib·TorchScript 모델은 `python -m ai.export_onnx models/...`로 ONNX를
만들어 로컬 CPU 추론까지 검증할 수 있다. GCS 보관은 `BUCKET`과 `MODEL_DIR`을 지정해
`deploy/ai/upload_model.sh`를 실행한다. 미채택 모델, ONNX가 없거나 해시·계약이 다른 모델은 업로드를 거부한다.
