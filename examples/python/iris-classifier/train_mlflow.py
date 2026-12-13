"""Train a small CPU model and log a Triton repository in MLflow."""

import os

import mlflow
import numpy as np
from mlflow_triton import sklearn as triton_sklearn
from sklearn.datasets import load_iris
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split


MODEL_NAME = "iris_cpu_test"


def train():
    iris = load_iris(as_frame=True)
    features = iris.data.astype(np.float32)
    features.columns = ["sepal_length", "sepal_width", "petal_length", "petal_width"]
    x_train, x_test, y_train, y_test = train_test_split(
        features, iris.target, test_size=0.2, random_state=42, stratify=iris.target
    )
    return LogisticRegression(max_iter=250).fit(x_train, y_train), x_test, y_test


def main():
    if not os.getenv("MLFLOW_TRACKING_URI"):
        raise SystemExit("MLFLOW_TRACKING_URI is missing. Run this in the connected code-server workspace.")

    mlflow.set_experiment("test")
    with mlflow.start_run(run_name="iris-cpu-triton") as run:
        model, x_test, y_test = train()
        accuracy = float(model.score(x_test, y_test))
        mlflow.log_params({"dataset": "iris", "estimator": "LogisticRegression", "device": "cpu"})
        mlflow.log_metric("accuracy", accuracy)
        info = triton_sklearn.log_model(
            model,
            name=MODEL_NAME,
            input_example=x_test.iloc[:2],
            device="cpu",
            registered_model_name=MODEL_NAME,
        )

    print(f"Run ID: {run.info.run_id}")
    print(f"Test accuracy: {accuracy:.1%}")
    print(f"Model: {info.model_uri}")
    print(f"Triton repository: model_repository/{MODEL_NAME}/")


if __name__ == "__main__":
    main()
