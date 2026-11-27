# Compare Iris FP32 and FP16 in Dev MLflow

This standalone example trains a classifier, registers it, loads the exact version returned by MLflow, and logs two ONNX conversions as separate engineering runs. Both packages contain a Triton config and a versioned ONNX file. All three runs use the same Dev artifact store.

From this directory, start a disposable local tracking server with a SQLite registry and local artifact storage. Use an empty working directory for the server's files.

```bash
uvx --from mlflow==3.14.0 mlflow server --host 127.0.0.1 --port 5000 --backend-store-uri sqlite:///iris.db --artifacts-destination ./artifacts
```

In another terminal, from the directory containing compare.py, run:

```bash
MLFLOW_TRACKING_URI=http://127.0.0.1:5000 uv run compare.py
```

You can also point MLFLOW_TRACKING_URI to your Dev server with registry and artifact write access. Supply `--task-id ID` to tag both runs with an existing task. The example runs independently of the engineering queue.

Open **iris-engineering-handoff**, select the two runs sharing a training run ID and compare accuracy and p95_ms. Each run contains **Artifacts → triton → iris**. The output scores follow the trained classifier's class order. Latency measures 300 single-input ONNX Runtime CPU calls after one warm-up. Each invocation creates a new registered training version and new runs. Production S3 and Kubernetes are outside this example.
