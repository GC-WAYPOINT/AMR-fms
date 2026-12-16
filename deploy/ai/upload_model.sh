#!/bin/sh
set -eu

: "${BUCKET:?BUCKET이 필요합니다}"
: "${MODEL_DIR:?MODEL_DIR이 필요합니다}"
PYTHON_BIN="${PYTHON:-python3}"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "$PYTHON_BIN 명령이 필요합니다" >&2
  exit 2
fi

if [ ! -f "$MODEL_DIR/model_card.json" ] || [ ! -f "$MODEL_DIR/model.onnx" ] || \
   [ ! -f "$MODEL_DIR/model.onnx.sha256" ] || [ ! -f "$MODEL_DIR/onnx.json" ]; then
  echo "model_card.json과 검증된 ONNX 산출물(model.onnx, 해시, onnx.json)이 필요합니다" >&2
  exit 2
fi
"$PYTHON_BIN" - "$MODEL_DIR" <<'PY'
import hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
card = json.loads((root / "model_card.json").read_text(encoding="utf-8"))
if not card.get("accepted"):
    raise SystemExit("accepted=true인 평가 완료 모델만 업로드할 수 있습니다")
metadata = json.loads((root / "onnx.json").read_text(encoding="utf-8"))
actual = hashlib.sha256((root / "model.onnx").read_bytes()).hexdigest()
recorded = (root / "model.onnx.sha256").read_text(encoding="utf-8").strip()
if actual != recorded or actual != metadata.get("sha256"):
    raise SystemExit("model.onnx SHA-256이 onnx.json 또는 해시 파일과 다릅니다")
if metadata.get("kind") != card.get("kind"):
    raise SystemExit("model_card와 onnx.json의 모델 종류가 다릅니다")
PY

DESTINATION="gs://$BUCKET/models/$(basename "$(dirname "$MODEL_DIR")")/$(basename "$MODEL_DIR")"
gcloud storage rsync "$MODEL_DIR" "$DESTINATION"
echo "$DESTINATION"
