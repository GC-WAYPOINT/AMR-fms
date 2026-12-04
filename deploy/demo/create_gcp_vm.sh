#!/bin/sh
set -eu

: "${PROJECT_ID:?PROJECT_ID가 필요합니다}"
: "${ZONE:?ZONE이 필요합니다}"
: "${FMS_IMAGE:?FMS_IMAGE가 필요합니다}"
: "${ROBOT_IMAGE:?ROBOT_IMAGE가 필요합니다}"

NAME="${VM_NAME:-amr-demo}"
MACHINE="${MACHINE_TYPE:-e2-standard-4}"
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"

if ! gcloud compute instances describe "$NAME" --project="$PROJECT_ID" --zone="$ZONE" >/dev/null 2>&1; then
  gcloud compute instances create "$NAME" \
    --project="$PROJECT_ID" --zone="$ZONE" --machine-type="$MACHINE" \
    --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
    --boot-disk-size=40GB --scopes=https://www.googleapis.com/auth/cloud-platform \
    --tags=http-server
fi

ip="$(gcloud compute instances describe "$NAME" --project="$PROJECT_ID" --zone="$ZONE" \
  --format='get(networkInterfaces[0].accessConfigs[0].natIP)')"
gcloud compute scp \
  "$SCRIPT_DIR/compose.gcp.yml" "$SCRIPT_DIR/mosquitto.conf" "$SCRIPT_DIR/remote_up.sh" \
  "$NAME:/tmp/amr-demo/" --project="$PROJECT_ID" --zone="$ZONE" --quiet
gcloud compute ssh "$NAME" --project="$PROJECT_ID" --zone="$ZONE" --quiet --command \
  "chmod +x /tmp/amr-demo/remote_up.sh && FMS_IMAGE='$FMS_IMAGE' ROBOT_IMAGE='$ROBOT_IMAGE' FMS_PUBLIC_URL='http://$ip:8000' /tmp/amr-demo/remote_up.sh"

echo "FMS: http://$ip:8000"
