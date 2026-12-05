#!/bin/sh
set -u

ROOT="${AMR_TRAINING_ROOT:-/opt/amr-training}"
BUCKET="$(curl -fsS -H 'Metadata-Flavor: Google' \
  http://metadata.google.internal/computeMetadata/v1/instance/attributes/bucket)"
gcloud storage rsync "$ROOT/checkpoints" "gs://$BUCKET/checkpoints" || true
gcloud storage rsync "$ROOT/output" "gs://$BUCKET/output" || true
