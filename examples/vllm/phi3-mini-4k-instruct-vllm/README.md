# Phi-3 Mini 4K Instruct with Triton vLLM

Small vLLM example for checking the Triton Control vLLM deploy path before
trying a larger model.

## Model

- Model: `microsoft/Phi-3-mini-4k-instruct`
- Backend: `vllm`
- Target: one CUDA GPU, up to 16 GB VRAM
- Artifact directory: `phi3_mini_4k_instruct/1/model/`
- Config: `phi3_mini_4k_instruct/1/model.json`

`model/` is not committed. Create it with the notebook.

## 1. Create Development Workspace

Open **Development → Workspaces**. If you have only task workspaces, select
**Create personal workspace**. In the **Create Workspace** form, enter a
**Workspace name** and use the following settings.

| Field | Value |
| --- | --- |
| Triton development image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| Use preinstalled code-server | Disabled |
| Workspace storage | At least `30Gi` |
| Advanced Settings → Resources → GPU count | `0` |

Select **Create Workspace**. Once the workspace is **Ready**, select its name
under **Development → Workspaces** and choose **Open in new tab** in the toolbar.

Install the Jupyter extension if needed. If the kernel is missing, run:

```bash
pip install notebook ipykernel
```

## 2. Create the Repository and Artifact

Choose one path:

### Option A: Use the Example Repository

Copy `examples/vllm/phi3-mini-4k-instruct-vllm` into `/workspace`.
Open `/workspace/phi3-mini-4k-instruct-vllm` in **Explorer**.

### Option B: Create the Structure with the Plugin

1. In code-server, right-click the destination in **Explorer** and choose
   **Triton Control: New Model Repository**.
2. Choose **Single model**.
3. Enter `model` for **Repository target folder name**.
4. Enter `phi3_mini_4k_instruct` as the model name.
5. Choose **vLLM** under **Model template**.
6. Upload and replace this example's `config.pbtxt`, `model.json`, notebook, and
   client into the generated repository with the context menu.

Open the notebook in **Explorer**, select the kernel and choose **Run All**.

```text
convert_phi3_mini_4k_instruct_to_vllm.ipynb
```

This writes:

```text
phi3_mini_4k_instruct/1/model/
phi3_mini_4k_instruct/1/model.json
```

The notebook progress bar can stay at `0%`. Check the real download progress
from the code-server terminal:

```bash
du -sh phi3_mini_4k_instruct/1/model/.cache/huggingface/download
ls -lh phi3_mini_4k_instruct/1/model/*.safetensors
```

The download is complete when both weight shards exist:

```text
phi3_mini_4k_instruct/1/model/model-00001-of-00002.safetensors
phi3_mini_4k_instruct/1/model/model-00002-of-00002.safetensors
```

If the size does not change for several minutes, interrupt the notebook cell and
run it again. Hugging Face resumes from the partial download.

Before deploying, verify that the model directory contains the downloaded
weights:

```bash
find phi3_mini_4k_instruct/1/model -maxdepth 1 -type f | head
```

If this prints nothing or the directory does not exist, rerun the notebook. The
deployment will fail with `Cannot find any model weights` when
`phi3_mini_4k_instruct/1/model/` is missing from the uploaded repository.

Default `model.json`:

```json
{
  "model": "./model",
  "tokenizer": "./model",
  "dtype": "float16",
  "max_model_len": 4096,
  "gpu_memory_utilization": 0.75,
  "trust_remote_code": true,
  "enforce_eager": true
}
```

## 3. Deploy

Use these deployment settings with the [code-server deployment form](../../README.md#deployment-screenshots).

| Field | Value |
| --- | --- |
| Triton image | `nvcr.io/nvidia/tritonserver:26.06-vllm-python-py3` |
| Resources → GPU count | At least `1` |

1. In code-server **Explorer**, right-click `phi3_mini_4k_instruct`,
   the model folder containing `config.pbtxt`.
2. Select **Triton Control: Deploy Model Repository** from the context menu.
3. Enter the **Deployment name** and **Triton image**. Choose the **S3 profile**
   and **Repository prefix**. Check **S3 upload target** before continuing.
4. Expand **Resources** and set **GPU count** as shown above.
5. Select **Upload and Deploy**.

If the webview fails because HTTPS is not trusted, run **Triton Control: Upload
Model Repository (Simple Wizard)** instead.

## 4. Test Inference

Use the Triton Control instance inference view first:

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `phi3_mini_4k_instruct` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste only the JSON from the curl command below into **JSON Body**.
5. Click **Send / Infer** and read **Response**.

For terminal testing, replace `localhost:8000` with the instance HTTP endpoint
unless you are port-forwarding it locally.

```bash
curl -X POST "http://localhost:8000/v2/models/phi3_mini_4k_instruct/generate" \
  -H "Content-Type: application/json" \
  -d '{
    "text_input": "Give me a small vLLM deployment checklist.",
    "parameters": {
      "stream": false,
      "max_tokens": 128,
      "temperature": 0.2,
      "top_p": 0.95
    }
  }'
```

The response contains `text_output`.

## Optional Python Client

Tests the deployed Triton instance over gRPC. Replace `localhost:8001` with the
instance gRPC endpoint unless you are port-forwarding it locally:

```bash
pip install tritonclient[grpc] numpy
python infer_client.py --url localhost:8001 "Give me a small vLLM deployment checklist."
```
