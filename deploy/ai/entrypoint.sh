#!/bin/sh
set -eu

mkdir -p "${CHECKPOINT_DIR:-/workspace/checkpoints}"
if [ -z "${TRAIN_CMD:-}" ]; then
  echo "TRAIN_CMD가 필요합니다. 예: python -m ai.train_congestion --data /workspace/datasets/v1" >&2
  exit 2
fi
exec sh -lc "$TRAIN_CMD"
