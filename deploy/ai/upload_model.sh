#!/bin/sh
set -eu

: "${BUCKET:?BUCKET이 필요합니다}"
: "${MODEL_DIR:?MODEL_DIR이 필요합니다}"
PYTHON_BIN="${PYTHON:-python3}"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "$PYTHON_BIN 명령이 필요합니다" >&2
  exit 2
fi

if [ ! -f "$MODEL_DIR/model_card.json" ] || \
   { [ ! -f "$MODEL_DIR/model.joblib" ] && [ ! -f "$MODEL_DIR/model.pt" ]; }; then
  echo "model_card.json과 model.joblib 또는 model.pt가 필요합니다" >&2
  exit 2
fi
"$PYTHON_BIN" - "$MODEL_DIR/model_card.json" <<'PY'
import json, sys
card = json.load(open(sys.argv[1], encoding="utf-8"))
if not card.get("accepted"):
    raise SystemExit("accepted=true인 평가 완료 모델만 업로드할 수 있습니다")
PY

DESTINATION="gs://$BUCKET/models/$(basename "$(dirname "$MODEL_DIR")")/$(basename "$MODEL_DIR")"
gcloud storage rsync "$MODEL_DIR" "$DESTINATION"
echo "$DESTINATION"
