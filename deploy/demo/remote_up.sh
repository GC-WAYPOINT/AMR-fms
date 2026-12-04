#!/bin/sh
set -eu

: "${FMS_IMAGE:?FMS_IMAGE가 필요합니다}"
: "${ROBOT_IMAGE:?ROBOT_IMAGE가 필요합니다}"
: "${FMS_PUBLIC_URL:?FMS_PUBLIC_URL이 필요합니다}"

if ! command -v docker >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y docker.io docker-compose-v2 curl python3
  sudo systemctl enable --now docker
fi

registry="$(printf '%s' "$FMS_IMAGE" | cut -d/ -f1)"
token="$(curl -fsS -H 'Metadata-Flavor: Google' \
  'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')"
printf '%s' "$token" | sudo docker login -u oauth2accesstoken --password-stdin "https://$registry"

cd "$(dirname "$0")"
cat > .env <<EOF
FMS_IMAGE=$FMS_IMAGE
ROBOT_IMAGE=$ROBOT_IMAGE
FMS_PUBLIC_URL=$FMS_PUBLIC_URL
EOF
sudo docker compose --env-file .env -f compose.gcp.yml pull
sudo docker compose --env-file .env -f compose.gcp.yml up -d --remove-orphans

attempt=0
until curl -fsS http://127.0.0.1:8000/health >/dev/null; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 30 ]; then
    sudo docker compose --env-file .env -f compose.gcp.yml ps
    exit 1
  fi
  sleep 2
done
sudo docker compose --env-file .env -f compose.gcp.yml ps
