"""채택 모델을 벡터 입력 ONNX로 내보내고 로컬 추론을 검증한다."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from contextlib import contextmanager

from ai.model_card import load_model_card


@contextmanager
def _onnx_integer_attribute_compatibility():
    """skl2onnx 1.20이 bool/uint8 혼합 배열을 내는 문제를 변환 중에만 보정한다."""

    import onnx
    from onnx import helper

    original = helper.make_attribute

    def compatible(key, value, doc_string=None, attr_type=None):
        integer_array = attr_type == onnx.AttributeProto.INTS or key == "nodes_missing_value_tracks_true"
        if integer_array and not isinstance(value, (str, bytes)):
            try:
                value = [int(item) for item in value]
            except TypeError:
                pass
        return original(key, value, doc_string=doc_string, attr_type=attr_type)

    helper.make_attribute = compatible
    try:
        yield
    finally:
        helper.make_attribute = original


def export(model_dir: str | Path, *, verify: bool = True) -> Path:
    import joblib
    import numpy as np
    from sklearn.pipeline import Pipeline
    from skl2onnx import convert_sklearn
    from skl2onnx.common.data_types import FloatTensorType

    directory = Path(model_dir)
    card = load_model_card(directory / "model_card.json")
    model = joblib.load(directory / "model.joblib")
    if card["kind"] == "anomaly":
        estimator = Pipeline([("scaler", model.scaler), ("autoencoder", model.estimator)])
        width = len(card["features"])
    else:
        estimator = model.estimator
        width = sum(
            len(model.categories[name]) if name in model.categorical else 1
            for name in model.features
        )
    with _onnx_integer_attribute_compatibility():
        converted = convert_sklearn(
            estimator, initial_types=[("features", FloatTensorType([None, width]))],
            target_opset=17,
        )
    target = directory / "model.onnx"
    target.write_bytes(converted.SerializeToString())
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (directory / "model.onnx.sha256").write_text(digest + "\n", encoding="utf-8")
    if verify:
        import onnxruntime as ort

        session = ort.InferenceSession(str(target), providers=["CPUExecutionProvider"])
        values = np.zeros((1, width), dtype=np.float32)
        outputs = session.run(None, {session.get_inputs()[0].name: values})
        if not outputs:
            raise RuntimeError("ONNX 검증 추론 결과가 없습니다")
    metadata = {"kind": card["kind"], "features": card["features"], "vector_width": width, "sha256": digest}
    (directory / "onnx.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="scikit-learn 모델 ONNX 변환")
    parser.add_argument("model_dir")
    parser.add_argument("--no-verify", action="store_true")
    args = parser.parse_args()
    print(export(args.model_dir, verify=not args.no_verify))


if __name__ == "__main__":
    main()
