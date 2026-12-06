#!/bin/sh
set -eu

ensure_runtime() {
  if ! command -v docker >/dev/null 2>&1 || ! command -v gcloud >/dev/null 2>&1; then
    apt-get update
    apt-get install -y docker.io curl ca-certificates gnupg
  fi
  if ! command -v gcloud >/dev/null 2>&1; then
    install -m 0755 -d /usr/share/keyrings
    curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg \
      | gpg --dearmor --yes -o /usr/share/keyrings/cloud.google.gpg
    printf '%s\n' \
      'deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main' \
      > /etc/apt/sources.list.d/google-cloud-sdk.list
    apt-get update
    apt-get install -y google-cloud-cli
  fi
  systemctl enable --now docker
}

meta() {
  curl -fsS -H 'Metadata-Flavor: Google' \
    "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1"
}

ROOT="${AMR_TRAINING_ROOT:-/opt/amr-training}"
ensure_runtime
BUCKET="$(meta bucket)"
IMAGE_URI="$(meta image_uri)"
TRAIN_CMD="$(meta train_cmd || true)"
SYNC_SEC="$(meta sync_sec || echo 60)"
KEEP_ON_FAILURE="$(meta keep_on_failure || echo false)"
mkdir -p "$ROOT/checkpoints" "$ROOT/output" "$ROOT/datasets"

# 같은 학습 명령을 이미 끝냈으면 다시 돌리지 않고 끈다 (끝난 뒤 실수로 VM 을 켠 경우)
CMD_HASH="$(printf '%s' "$IMAGE_URI $TRAIN_CMD" | sha256sum | cut -c1-16)"
if [ -f "$ROOT/output/.done-$CMD_HASH" ]; then
  echo "이미 끝난 학습이다 ($CMD_HASH). VM 을 끈다."
  shutdown -h now
  exit 0
fi

gcloud storage rsync "gs://$BUCKET/checkpoints" "$ROOT/checkpoints" || true
gcloud storage rsync "gs://$BUCKET/datasets" "$ROOT/datasets" || true
docker pull "$IMAGE_URI"

# 체크포인트를 주기적으로 Cloud Storage 에 올린다. 선점 통지(약 30초) 안에 shutdown 스크립트가 못 올려도
# 최대 SYNC_SEC 초 분량만 잃는다 (설계서 2.3 ①: epoch 마다 Cloud Storage 에 저장).
( while sleep "$SYNC_SEC"; do gcloud storage rsync "$ROOT/checkpoints" "gs://$BUCKET/checkpoints" >/dev/null 2>&1 || true; done ) &
SYNC_PID=$!

set +e
# AMR_RESUME=1: 학습 스크립트가 체크포인트가 있으면 다음 epoch 부터 잇는다 (선점 뒤 다시 켠 경우).
docker run --rm \
  -e TRAIN_CMD="$TRAIN_CMD" \
  -e CHECKPOINT_DIR=/workspace/checkpoints \
  -e AMR_RESUME=1 \
  -v "$ROOT:/workspace" \
  "$IMAGE_URI"
status=$?
set -e
kill "$SYNC_PID" 2>/dev/null || true

gcloud storage rsync "$ROOT/checkpoints" "gs://$BUCKET/checkpoints"
gcloud storage rsync "$ROOT/output" "gs://$BUCKET/output"
if [ "$status" -eq 0 ]; then
  touch "$ROOT/output/.done-$CMD_HASH"
  shutdown -h now
elif [ "$KEEP_ON_FAILURE" != "true" ]; then
  # 실패해도 켜 둔 채 비용이 나가지 않게 끈다. 원인을 보려면 메타데이터 keep_on_failure=true.
  echo "학습 실패 (종료 코드 $status). 로그·체크포인트를 올렸고 VM 을 끈다."
  shutdown -h now
fi
exit "$status"
