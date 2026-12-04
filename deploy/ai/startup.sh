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
mkdir -p "$ROOT/checkpoints" "$ROOT/output" "$ROOT/datasets"

gcloud storage rsync "gs://$BUCKET/checkpoints" "$ROOT/checkpoints" || true
gcloud storage rsync "gs://$BUCKET/datasets" "$ROOT/datasets" || true
docker pull "$IMAGE_URI"

set +e
docker run --rm \
  -e TRAIN_CMD="$TRAIN_CMD" \
  -e CHECKPOINT_DIR=/workspace/checkpoints \
  -v "$ROOT:/workspace" \
  "$IMAGE_URI"
status=$?
set -e

gcloud storage rsync "$ROOT/checkpoints" "gs://$BUCKET/checkpoints"
gcloud storage rsync "$ROOT/output" "gs://$BUCKET/output"
if [ "$status" -eq 0 ]; then
  shutdown -h now
fi
exit "$status"
