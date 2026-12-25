# Iris Classifier

Small scikit-learn Iris classifier served with Triton's Python backend.

## Model

- Model: `RandomForestClassifier`
- Artifact: `iris_classifier/1/model.joblib`
- Backend: `python`
- Input: `FEATURES`, `FP32`, shape `[4]`
- Outputs:
  - `CLASS_ID`, `INT64`, shape `[1]`
  - `PROBABILITIES`, `FP32`, shape `[3]`

Use Triton Control's **Extra Python Packages** field to install `scikit-learn`
and `joblib` before Triton starts.

## 1. Create Development Workspace

Open **Development → Workspaces**. If you have only task workspaces, select
**Create personal workspace**. In the **Create Workspace** form, enter a
**Workspace name** and use the following settings.

| Field | Value |
| --- | --- |
| Triton development image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| Use preinstalled code-server | Disabled |
| Workspace storage | At least `20Gi` |
| Advanced Settings → Resources → GPU count | `0` |

Select **Create Workspace**. Once the workspace is **Ready**, select its name
under **Development → Workspaces** and choose **Open in new tab** in the toolbar.

Install the Jupyter extension if needed. If the Python notebook kernel is
missing, run:

```bash
pip install notebook ipykernel
```

## 2. Create the Repository and Artifact

Choose one path:

### Option A: Use the Example Repository

Copy `examples/python/iris-classifier` into `/workspace`.
Open `/workspace/iris-classifier` in **Explorer**.

### Option B: Create the Structure with the Plugin

1. In code-server, right-click the destination in **Explorer** and choose
   **Triton Control: New Model Repository**.
2. Choose **Single model**.
3. Enter `model` for **Repository target folder name**.
4. Enter `iris_classifier` as the model name.
5. Choose **Python backend** under **Model template**.
6. Upload and replace this example's `config.pbtxt`, `model.py`, and notebook into the
   generated repository with the context menu.

Open the notebook in **Explorer**, select the kernel and choose **Run All**.

```text
create_iris_classifier.ipynb
```

This writes:

```text
iris_classifier/1/model.joblib
```

## 3. Deploy

Use these deployment settings with the [code-server deployment form](../../README.md#deployment-screenshots).

| Field | Value |
| --- | --- |
| Triton image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| Resources → GPU count | `0`; `config.pbtxt` uses `KIND_CPU` |
| Extra Python Packages | `scikit-learn` and `joblib` |

1. In code-server **Explorer**, right-click `iris_classifier`,
   the model folder containing `config.pbtxt`.
2. Select **Triton Control: Deploy Model Repository** from the context menu.
3. Enter the **Deployment name** and **Triton image**. Choose the **S3 profile**
   and **Repository prefix**. Check **S3 upload target** before continuing.
4. Expand **Resources** and set **GPU count** as shown above.
   Enter the listed dependencies under **Extra Python Packages**, one per line.
5. Select **Upload and Deploy**.

## 4. Test Inference

Use the Triton Control instance inference view first:

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `iris_classifier` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste only the JSON from the curl command below into **JSON Body**.
5. Click **Send / Infer** and read **Response**.

For terminal testing, replace `localhost:8000` with the instance HTTP endpoint
unless you are port-forwarding it locally.

```bash
curl -X POST "http://localhost:8000/v2/models/iris_classifier/infer" \
  -H "Content-Type: application/json" \
  -d '{
    "inputs": [
      {
        "name": "FEATURES",
        "shape": [2, 4],
        "datatype": "FP32",
        "data": [
          5.1, 3.5, 1.4, 0.2,
          6.7, 3.1, 4.7, 1.5
        ]
      }
    ],
    "outputs": [
      { "name": "CLASS_ID" },
      { "name": "PROBABILITIES" }
    ]
  }'
```

## Optional Python Client

The Python client also calls the deployed Triton instance. Change the client URL
if your instance is not reachable at `localhost:8000`.

```bash
pip install tritonclient[http] numpy
python infer_client.py --url localhost:8000
```
