#!/bin/sh
set -eu

: "${PROJECT_ID:?PROJECT_ID가 필요합니다}"
: "${ZONE:?ZONE이 필요합니다}"
: "${BUCKET:?BUCKET이 필요합니다}"
: "${IMAGE_URI:?IMAGE_URI가 필요합니다}"

NAME="${VM_NAME:-amr-ai-train}"
MACHINE="${MACHINE_TYPE:-n2-standard-4}"
SERVICE_ACCOUNT_ARG=""
if [ -n "${SERVICE_ACCOUNT:-}" ]; then
  SERVICE_ACCOUNT_ARG="--service-account=${SERVICE_ACCOUNT}"
fi

gcloud compute instances create "$NAME" \
  --project="$PROJECT_ID" \
  --zone="$ZONE" \
  --machine-type="$MACHINE" \
  --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size="${BOOT_DISK_SIZE:-50GB}" \
  --provisioning-model=SPOT \
  --instance-termination-action=STOP \
  --scopes=https://www.googleapis.com/auth/cloud-platform \
  --metadata="bucket=${BUCKET},image_uri=${IMAGE_URI},train_cmd=${TRAIN_CMD:-},sync_sec=${SYNC_SEC:-60},keep_on_failure=${KEEP_ON_FAILURE:-false}" \
  --metadata-from-file=startup-script="$(dirname "$0")/startup.sh",shutdown-script="$(dirname "$0")/shutdown.sh" \
  $SERVICE_ACCOUNT_ARG
