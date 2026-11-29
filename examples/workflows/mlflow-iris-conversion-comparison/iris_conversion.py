"""Export the fitted Iris pipeline as a Triton ONNX repository."""

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper


def write_repository(root, model, dtype):
    folder = root / "iris"
    version = folder / "1"
    version.mkdir(parents=True)
    tensor_type = TensorProto.FLOAT if dtype == np.float32 else TensorProto.FLOAT16
    scaler = model.named_steps["scaler"]
    classifier = model.named_steps["classifier"]
    # Fold StandardScaler into the affine transform for raw Iris features.
    coefficients = classifier.coef_.T / scaler.scale_[:, None]
    intercept = classifier.intercept_ - scaler.mean_ @ coefficients
    weights = numpy_helper.from_array(coefficients.astype(dtype), "weights")
    bias = numpy_helper.from_array(intercept.astype(dtype), "bias")
    graph = helper.make_graph(
        [
            helper.make_node("MatMul", ["features", "weights"], ["linear"]),
            helper.make_node("Add", ["linear", "bias"], ["scores"]),
        ],
        "iris",
        [helper.make_tensor_value_info("features", tensor_type, [None, 4])],
        [helper.make_tensor_value_info("scores", tensor_type, [None, 3])],
        [weights, bias],
    )
    network = helper.make_model(
        graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=8
    )
    onnx.checker.check_model(network)
    onnx.save(network, version / "model.onnx")
    precision = "FP32" if dtype == np.float32 else "FP16"
    (folder / "config.pbtxt").write_text(
        f'name: "iris"\nplatform: "onnxruntime_onnx"\nmax_batch_size: 32\n'
        f'input [{{ name: "features" data_type: TYPE_{precision} dims: [4] }}]\n'
        f'output [{{ name: "scores" data_type: TYPE_{precision} dims: [3] }}]\n'
    )
    return version / "model.onnx"
