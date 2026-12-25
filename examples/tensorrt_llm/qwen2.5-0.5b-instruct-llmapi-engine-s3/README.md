# Qwen2.5 0.5B Instruct with Native TensorRT-LLM Backend and Triton S3

Production-style variant for Qwen2.5. The notebook downloads the Hugging Face
model, selects the private TensorRT engine implementation of the LLM API, and
saves it with `_TrtLLM.save()` inside the prepared Triton model repository. Triton then
loads the saved engine directly, so engine construction is not part of the
deployment startup.

## Model

- Model: `Qwen/Qwen2.5-0.5B-Instruct`
- Triton backend: `tensorrtllm`
- Runtime: native Triton TensorRT-LLM backend
- Model name: `qwen2_5_0_5b_instruct_llmapi_engine`
- Model directory: `qwen2_5_0_5b_instruct_llmapi_engine/`
- Saved engine directory: `qwen2_5_0_5b_instruct_llmapi_engine/1/`
- Tokenizer directory: `qwen2_5_0_5b_instruct_llmapi_engine/1/`
- Runtime config: `qwen2_5_0_5b_instruct_llmapi_engine/config.pbtxt`
- Endpoint: `/v2/models/qwen2_5_0_5b_instruct_llmapi_engine/infer`

Generated `hf_model/`, engine files under `qwen2_5_0_5b_instruct_llmapi_engine/1/`, and
tokenizer files under `qwen2_5_0_5b_instruct_llmapi_engine/1/` are not committed.
Create them with the notebook before deploying.

## 1. Create Development Workspace

Open **Development → Workspaces**. If you have only task workspaces, select
**Create personal workspace**. In the **Create Workspace** form, enter a
**Workspace name** and use the following settings.

| Field | Value |
| --- | --- |
| Triton development image | `nvcr.io/nvidia/tritonserver:26.06-trtllm-python-py3` |
| Use preinstalled code-server | Disabled |
| Workspace storage | At least `30Gi` |
| Advanced Settings → Resources → GPU count | `1` |

Select **Create Workspace**. Once the workspace is **Ready**, select its name
under **Development → Workspaces** and choose **Open in new tab** in the toolbar.

Install the Jupyter extension if needed. Prefer kernel from Triton virtual
environment:

```bash
/opt/venv-tritonserver/bin/python -m pip install notebook ipykernel
/opt/venv-tritonserver/bin/python -m ipykernel install --user \
  --name tritonserver --display-name "Python (Triton Server)"
```

Select **Python (Triton Server)** as notebook kernel. Notebook also discovers
`/opt/venv-tritonserver` packages when system Python 3.12 kernel is used.

For private or gated Hugging Face models, set `HF_TOKEN` before running the
download cell.

Unlike the non-engine example, this notebook calls `LLM.save()` to save a
TensorRT engine. The development workspace therefore needs a GPU. The build
GPU and serving GPU should have the same architecture. Use the same Triton
image tag for preparation and deployment.

## 2. Create the Repository and Engine

Keep the notebook and model folder together in one example directory.

### Option A: Use the Example Repository

Copy `examples/tensorrt_llm/qwen2.5-0.5b-instruct-llmapi-engine-s3` into `/workspace`.
Check the repository path in **Explorer**.

```text
/workspace/qwen2.5-0.5b-instruct-llmapi-engine-s3/
```

Do not copy the folder into itself.

### Option B: Create the Structure with the Plugin

1. In code-server, right-click the destination in **Explorer** and choose
   **Triton Control: New Model Repository**.
2. Choose **Single model**.
3. Enter `qwen2.5-0.5b-instruct-llmapi-engine-s3` as the repository target
   folder name.
4. Enter `qwen2_5_0_5b_instruct_llmapi_engine` as the model name.
5. Choose **TensorRT-LLM** under **Model template**.
6. Copy this example's notebook, README, client, and `config.pbtxt` into the
   repository folder.

Open the notebook in **Explorer**, select the kernel and choose **Run All**.

```text
prepare_qwen2_5_0_5b_llmapi_engine_s3.ipynb
```

The notebook writes:

```text
qwen2_5_0_5b_instruct_llmapi_engine/config.pbtxt
qwen2_5_0_5b_instruct_llmapi_engine/1/config.json
qwen2_5_0_5b_instruct_llmapi_engine/1/rank0.engine
qwen2_5_0_5b_instruct_llmapi_engine/1/tokenizer.json
```

`config.pbtxt` is part of this example. Native `tensorrtllm` backend loads the
saved engine directly; no `model.py` exists or is required. Tokenizer is kept
for the external inference client, not loaded by Triton backend.

Before deploying, verify that the generated repository is complete:

```bash
test -f qwen2_5_0_5b_instruct_llmapi_engine/config.pbtxt
test -f qwen2_5_0_5b_instruct_llmapi_engine/1/config.json
test -f qwen2_5_0_5b_instruct_llmapi_engine/1/rank0.engine
test -f qwen2_5_0_5b_instruct_llmapi_engine/1/tokenizer.json
```

## 3. Deploy

Use these deployment settings with the [code-server deployment form](../../README.md#deployment-screenshots).

| Field | Value |
| --- | --- |
| Triton image | `nvcr.io/nvidia/tritonserver:26.06-trtllm-python-py3` |
| Resources → GPU count | `1` |
| Resources → RAM | At least `12Gi`; use `16Gi` if available |
| Repository sync (automatic) | Sidecar sync to `/models` |
| Model control → Load mode | Explicit mode |

1. In code-server **Explorer**, right-click `qwen2_5_0_5b_instruct_llmapi_engine`,
   the model folder containing `config.pbtxt`.
2. Select **Triton Control: Deploy Model Repository** from the context menu.
3. Enter the **Deployment name** and **Triton image**. Choose the **S3 profile**
   and **Repository prefix**. Check **S3 upload target** before continuing.
4. Expand **Resources** and set **GPU count** and **RAM** as shown above.
   Under **Model control → Load mode**, select **Explicit mode**.
5. Select **Upload and Deploy**.

The code-server deployment extension detects the native `tensorrtllm` backend
and selects sidecar repository sync. Triton Control downloads the repository to
the stable `/models` mount used by the absolute `engine_dir` in `config.pbtxt`.

Build GPU architecture and deploy GPU architecture must match. Rebuild the
engine when the image tag, TensorRT-LLM version, GPU architecture, or engine
build settings change.

Use explicit model control on memory-constrained GPUs. To apply a changed
`config.pbtxt`, unload the model, save the file, and load the model again. A
poll-based live reload may try to initialize the replacement before releasing
the current engine and can run out of GPU memory.

Do not deploy this example with a `4Gi` container memory limit. If Kubernetes
reports `OOMKilled` with exit code `137`, increase the Triton deployment memory
and redeploy.

## 4. Test Inference

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `qwen2_5_0_5b_instruct_llmapi_engine` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste the JSON from the curl command into **JSON Body** and click **Send / Infer**.

Native backend accepts token IDs. Replace `localhost:8000` with instance HTTP
endpoint unless port-forwarding locally. Following request uses example token
IDs; use Python client below for prompt tokenization and response decoding.

```bash
curl -X POST "http://localhost:8000/v2/models/qwen2_5_0_5b_instruct_llmapi_engine/infer" \
  -H "Content-Type: application/json" \
  -d '{
    "inputs": [
      {
        "name": "input_ids",
        "shape": [1, 3],
        "datatype": "INT32",
        "data": [[9707, 498, 30]]
      },
      {
        "name": "input_lengths",
        "shape": [1, 1],
        "datatype": "INT32",
        "data": [[3]]
      },
      {
        "name": "request_output_len",
        "shape": [1, 1],
        "datatype": "INT32",
        "data": [[80]]
      }
    ],
    "outputs": [{ "name": "output_ids" }, { "name": "sequence_length" }]
  }'
```

If loading fails with insufficient GPU memory after editing `config.pbtxt`,
unload the old model first or restart Triton before loading the new
configuration.

## Optional Python Client

```bash
python3 -m pip install requests transformers
python3 infer_client.py --url localhost:8000 "Give me a compact TensorRT-LLM production checklist."
```
