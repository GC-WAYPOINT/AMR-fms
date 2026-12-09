"""채택 모델을 ONNX로 내보내고 로컬 추론 결과를 검증한다."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from contextlib import contextmanager
from typing import Any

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


def _torch_input_contract(card: dict[str, Any]) -> tuple[list[int], str]:
    """TorchScript 후보의 model_card만으로 고정 입력 모양을 복원한다."""

    params = card["params"]
    algorithm = str(params.get("algorithm", ""))
    if algorithm == "tgcn":
        nodes = params.get("graph_nodes")
        if not isinstance(nodes, list) or not nodes:
            raise ValueError("T-GCN ONNX 변환에는 params.graph_nodes가 필요합니다")
        return [1, int(params.get("window", 0)), len(nodes), len(card["features"])], algorithm
    if algorithm == "lstm":
        return [1, int(params.get("window", 0)), len(card["features"])], algorithm
    if algorithm == "lstm_autoencoder":
        windows = int(params.get("windows", 0))
        if windows <= 0 or len(card["features"]) % windows:
            raise ValueError("LSTM-AE ONNX 변환에는 올바른 params.windows가 필요합니다")
        return [1, windows, len(card["features"]) // windows], algorithm
    raise ValueError(f"지원하지 않는 TorchScript 알고리즘입니다: {algorithm or 'unknown'}")


def _same_prediction(expected, actual) -> None:
    import numpy as np

    left = np.asarray(expected, dtype=np.float32).squeeze()
    right = np.asarray(actual, dtype=np.float32).squeeze()
    if left.shape != right.shape or not np.allclose(left, right, rtol=1e-4, atol=1e-5):
        raise RuntimeError("ONNX 검증 결과가 원본 모델과 허용 오차 안에서 일치하지 않습니다")


def export(model_dir: str | Path, *, verify: bool = True) -> Path:
    import numpy as np

    directory = Path(model_dir)
    card = load_model_card(directory / "model_card.json")
    joblib_path = directory / "model.joblib"
    torchscript_path = directory / "model.pt"
    target = directory / "model.onnx"
    if joblib_path.is_file():
        import joblib
        from sklearn.pipeline import Pipeline
        from skl2onnx import convert_sklearn
        from skl2onnx.common.data_types import FloatTensorType

        model = joblib.load(joblib_path)
        if card["kind"] == "anomaly":
            estimator = Pipeline([("scaler", model.scaler), ("autoencoder", model.estimator)])
            width = len(card["features"])
        else:
            estimator = model.estimator
            width = sum(
                len(model.categories[name]) if name in model.categorical else 1
                for name in model.features
            )
        values = np.zeros((1, width), dtype=np.float32)
        with _onnx_integer_attribute_compatibility():
            converted = convert_sklearn(
                estimator, initial_types=[("features", FloatTensorType([None, width]))],
                target_opset=17,
            )
        target.write_bytes(converted.SerializeToString())
        expected = estimator.predict(values)
        input_shape: list[int | None] = [None, width]
        artifact = joblib_path.name
    elif torchscript_path.is_file():
        import torch

        shape, _ = _torch_input_contract(card)
        if any(value <= 0 for value in shape):
            raise ValueError("TorchScript ONNX 입력 크기는 모두 양수여야 합니다")
        model = torch.jit.load(str(torchscript_path), map_location="cpu").eval()
        values_tensor = torch.zeros(shape, dtype=torch.float32)
        with torch.no_grad():
            expected = model(values_tensor).detach().cpu().numpy()
        torch.onnx.export(
            model, values_tensor, str(target), input_names=["features"],
            output_names=["prediction"], opset_version=17, dynamo=False,
            dynamic_axes={"features": {0: "batch"}, "prediction": {0: "batch"}},
        )
        values = values_tensor.numpy()
        input_shape = [None, *shape[1:]]
        artifact = torchscript_path.name
    else:
        raise FileNotFoundError("model.joblib 또는 model.pt가 필요합니다")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (directory / "model.onnx.sha256").write_text(digest + "\n", encoding="utf-8")
    if verify:
        import onnxruntime as ort

        session = ort.InferenceSession(str(target), providers=["CPUExecutionProvider"])
        outputs = session.run(None, {session.get_inputs()[0].name: values})
        if not outputs:
            raise RuntimeError("ONNX 검증 추론 결과가 없습니다")
        _same_prediction(expected, outputs[0])
    metadata = {
        "kind": card["kind"], "features": card["features"], "source_artifact": artifact,
        "input": {"name": "features", "shape": input_shape},
        "output": {"name": "prediction"}, "sha256": digest,
    }
    (directory / "onnx.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="joblib·TorchScript 모델 ONNX 변환")
    parser.add_argument("model_dir")
    parser.add_argument("--no-verify", action="store_true")
    args = parser.parse_args()
    print(export(args.model_dir, verify=not args.no_verify))


if __name__ == "__main__":
    main()
