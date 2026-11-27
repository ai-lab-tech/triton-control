# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["mlflow==3.14.0", "scikit-learn>=1.5,<1.9", "skops", "onnx>=1.16,<2", "onnxruntime>=1.20,<2"]
# ///
"""Track FP32 and FP16 conversions of one registered Iris classifier."""

import argparse
from pathlib import Path
import tempfile
import time

import mlflow
import mlflow.sklearn
import numpy as np
import onnx
import onnxruntime as ort
from onnx import TensorProto, helper, numpy_helper
from sklearn.datasets import load_iris
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split


def write_repository(root, model, dtype):
    folder = root / "iris"
    version = folder / "1"
    version.mkdir(parents=True)
    tensor_type = TensorProto.FLOAT if dtype == np.float32 else TensorProto.FLOAT16
    weights = numpy_helper.from_array(model.coef_.T.astype(dtype), "weights")
    bias = numpy_helper.from_array(model.intercept_.astype(dtype), "bias")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--task-id", help="Existing engineering task ID to record as a tag"
    )
    args = parser.parse_args()
    x, y = load_iris(return_X_y=True)
    train, test, labels, expected = train_test_split(
        x, y, stratify=y, test_size=0.3, random_state=42
    )
    mlflow.set_experiment("iris-training")
    with mlflow.start_run(run_name="iris-logistic-regression") as training:
        trained = LogisticRegression(max_iter=500).fit(train, labels)
        info = mlflow.sklearn.log_model(
            trained,
            name="iris",
            registered_model_name="iris-training-model",
            serialization_format="skops",
            input_example=train[:1],
        )
    source = f"models:/iris-training-model/{info.registered_model_version}"
    model = mlflow.sklearn.load_model(source)
    tags = {"source_model_uri": source, "training_run_id": training.info.run_id}
    if args.task_id:
        tags["task_id"] = args.task_id
    mlflow.set_experiment("iris-engineering-handoff")
    for precision, dtype in [("fp32", np.float32), ("fp16", np.float16)]:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mlflow.start_run(run_name=f"iris-onnx-{precision}", tags=tags),
        ):
            path = write_repository(Path(tmp), model, dtype)
            session = ort.InferenceSession(
                str(path), providers=["CPUExecutionProvider"]
            )
            features = test.astype(dtype)
            scores = session.run(None, {"features": features})[0]
            correct = int(np.sum(model.classes_[scores.argmax(axis=1)] == expected))
            single = {"features": features[:1]}
            session.run(None, single)
            samples = []
            for _ in range(300):
                start = time.perf_counter_ns()
                session.run(None, single)
                samples.append((time.perf_counter_ns() - start) / 1e6)
            mlflow.log_params(
                {
                    "precision": precision,
                    "opset": 17,
                    "provider": "CPUExecutionProvider",
                    "split_seed": 42,
                    "test_size": len(test),
                    "timed_calls": 300,
                }
            )
            mlflow.log_metrics(
                {
                    "correct": correct,
                    "accuracy": correct / len(test),
                    "p95_ms": float(np.percentile(samples, 95)),
                }
            )
            mlflow.log_artifacts(tmp, artifact_path="triton")


if __name__ == "__main__":
    main()
