# DistilBERT Sentiment on GPU

TorchScript DistilBERT sentiment classifier served with Triton's native
PyTorch/LibTorch backend.

## Model

- Source model: `distilbert-base-uncased-finetuned-sst-2-english`
- Served artifact: `distilbert_sentiment/1/model.pt`
- Backend/platform: `pytorch_libtorch`
- Target: GPU
- Input:
  - `input__0`, `INT64`, shape `[32]`
  - `input__1`, `INT64`, shape `[32]`
- Output: `output__0`, `FP32`, shape `[2]`

## 1. Create Development Workspace

Open **Development → Workspaces**. If you have only task workspaces, select
**Create personal workspace**. In the **Create Workspace** form, enter a
**Workspace name** and use the following settings.

| Field | Value |
| --- | --- |
| Triton development image | `nvcr.io/nvidia/pytorch:26.06-py3` |
| Use preinstalled code-server | Disabled |
| Workspace storage | At least `20Gi` |
| Advanced Settings → Resources → GPU count | `1` |

Select **Create Workspace**. Once the workspace is **Ready**, select its name
under **Development → Workspaces** and choose **Open in new tab** in the toolbar.

The workspace uses NVIDIA's PyTorch image because the notebook exports the
TorchScript artifact with Python `torch`. The deployment step below still uses
the Triton image because Triton serves the exported artifact with the
PyTorch/LibTorch backend.

## 2. Create the Repository and Artifact

Choose one path:

### Option A: Use the Example Repository

Copy `examples/libtorch/distilbert-sentiment-gpu` into `/workspace`.
Open `/workspace/distilbert-sentiment-gpu` in **Explorer**.

### Option B: Create the Structure with the Plugin

1. In code-server, right-click the destination in **Explorer** and choose
   **Triton Control: New Model Repository**.
2. Choose **Single model**.
3. Enter `model` for **Repository target folder name**.
4. Enter `distilbert_sentiment` as the model name.
5. Choose **PyTorch / LibTorch** under **Model template**.
6. Upload and replace this example's `config.pbtxt` and notebook into the generated
   repository with the context menu.

Open the notebook in **Explorer**, select the kernel and choose **Run All**.

```text
create_distilbert_sentiment.ipynb
```

This writes:

```text
distilbert_sentiment/1/model.pt
```

## 3. Deploy

Use these deployment settings with the [code-server deployment form](../../README.md#deployment-screenshots).

| Field | Value |
| --- | --- |
| Triton image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| Resources → GPU count | At least `1`; `config.pbtxt` uses `KIND_GPU` |

1. In code-server **Explorer**, right-click `distilbert_sentiment`,
   the model folder containing `config.pbtxt`.
2. Select **Triton Control: Deploy Model Repository** from the context menu.
3. Enter the **Deployment name** and **Triton image**. Choose the **S3 profile**
   and **Repository prefix**. Check **S3 upload target** before continuing.
4. Expand **Resources** and set **GPU count** as shown above.
5. Select **Upload and Deploy**.

## 4. Test Inference

Use the Triton Control instance inference view first:

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `distilbert_sentiment` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste only the JSON from the curl command below into **JSON Body**.
5. Click **Send / Infer** and read **Response**.

For terminal testing, replace `localhost:8000` with the instance HTTP endpoint
unless you are port-forwarding it locally.

This sends token IDs for a short positive sentence.

```bash
curl -X POST "http://localhost:8000/v2/models/distilbert_sentiment/infer" \
  -H "Content-Type: application/json" \
  -d '{
    "inputs": [
      {
        "name": "input__0",
        "shape": [1, 32],
        "datatype": "INT64",
        "data": [
          101, 2023, 3185, 2003, 10392, 102,
          0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
          0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
          0, 0, 0, 0, 0, 0
        ]
      },
      {
        "name": "input__1",
        "shape": [1, 32],
        "datatype": "INT64",
        "data": [
          1, 1, 1, 1, 1, 1,
          0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
          0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
          0, 0, 0, 0, 0, 0
        ]
      }
    ],
    "outputs": [{ "name": "output__0" }]
  }'
```

Label `0` is negative and label `1` is positive.

## Optional Python Client

The Python client also calls the deployed Triton instance. Change the client URL
if your instance is not reachable at `localhost:8000`.

Tokenizes normal text before sending it to Triton:

```bash
pip install tritonclient[http] numpy transformers
python infer_client.py --url localhost:8000
```
