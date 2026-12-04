# AI 학습 Spot VM

이 폴더는 GCP Spot VM에서 학습 컨테이너를 실행하고 선점 뒤 epoch 체크포인트로 재개하기 위한 파일이다.
실제 클라우드 생성 명령은 자동으로 실행되지 않는다.

1. `deploy/ai/Dockerfile`을 빌드해 Artifact Registry에 올린다.
2. 데이터셋을 `gs://버킷/datasets/`에 두고 서비스 계정에는 해당 버킷과 이미지 읽기·쓰기만 허용한다.
3. `PROJECT_ID`, `ZONE`, `BUCKET`, `IMAGE_URI`, `TRAIN_CMD`를 지정한 뒤 `create_spot_vm.sh`를 실행한다.
   VM은 Ubuntu 24.04로 만들며 시작 스크립트가 Docker와 Google Cloud CLI를 확인해 없으면 설치한다.
4. 시작 스크립트는 체크포인트를 내려받아 컨테이너를 실행한다. 정상 종료하면 결과를 올리고 VM을 종료한다.
5. Spot 선점 시 shutdown 스크립트가 체크포인트를 올린다. 새 VM은 `latest.json`을 읽어 다음 epoch부터 시작한다.

학습 루프는 매 epoch 끝에 `CheckpointStore.save()`를 호출하고 시작할 때 `latest()` 또는
`next_epoch()`을 사용한다. 모델 가중치는 `payload`로 함께 저장하면 SHA-256 검증 후 재개된다.

평가에서 `accepted=true`가 된 모델은 `python -m ai.export_onnx models/...`로 ONNX를
만들어 로컬 CPU 추론까지 검증할 수 있다. GCS 보관은 `BUCKET`과 `MODEL_DIR`을 지정해
`deploy/ai/upload_model.sh`를 실행한다. 미채택 모델은 스크립트가 업로드를 거부한다.
