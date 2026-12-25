# DistilBERT SQuAD Question Answering with TensorRT

Question-answering pipeline served as one Triton ensemble with a TensorRT plan
in the middle:

```text
preprocess -> distilbert_squad_trt -> postprocess
```

The public endpoint accepts normal text strings and returns the extracted answer
span plus a confidence-like score.

## Model

- Model: `distilbert-base-cased-distilled-squad`
- Public model: `distilbert_squad_pipeline`
- Artifact: `distilbert_squad_trt/1/model.plan`
- Tokenizer artifact: `preprocess/1/tokenizer/`
- Backends: `ensemble`, `python`, `tensorrt_plan`
- Inputs:
  - `QUESTION`, `BYTES`, shape `[1]`
  - `CONTEXT`, `BYTES`, shape `[1]`
- Outputs:
  - `ANSWER`, `BYTES`, shape `[1]`
  - `SCORE`, `FP32`, shape `[1]`

`model.plan` and `tokenizer/` are not committed. Create them with the notebook.

TensorRT plan files are hardware and runtime specific. Build this example on
the same GPU class, with the same Triton image, that you will use for serving.
Rebuild the plan if the GPU, CUDA, TensorRT, or Triton image changes.

## 1. Create Development Workspace

Open **Development → Workspaces**. If you have only task workspaces, select
**Create personal workspace**. In the **Create Workspace** form, enter a
**Workspace name** and use the following settings.

| Field | Value |
| --- | --- |
| Triton development image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| Use preinstalled code-server | Disabled |
| Workspace storage | At least `20Gi` |
| Advanced Settings → Resources → GPU count | `1` |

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

Copy `examples/tensorrt/distilbert-squad-question-answering-tensorrt` into `/workspace`.
Open `/workspace/distilbert-squad-question-answering-tensorrt` in **Explorer**.

### Option B: Create the Structure with the Plugin

1. In code-server, right-click the destination in **Explorer** and choose
   **Triton Control: New Model Repository**.
2. Choose **Ensemble pipeline**, enter the **Repository target folder name**,
   then select **Python -> TensorRT -> Python**.
3. Use `distilbert_squad_pipeline` as the public ensemble model.
4. Use `preprocess`, `distilbert_squad_trt`, and `postprocess` as the step
   names.
5. Replace the generated template configs with this example's `config.pbtxt`
   files, then copy the Python models, helper scripts, and notebook into the
   generated repository.

The plugin creates a starter structure. Its generated specs are placeholders;
for this example, the final tensor names, shapes, data types, and ensemble maps
must match the `config.pbtxt` files committed here.

Keep `distilbert_squad_pipeline/1/.keep` in the repository and upload it with
the model files. Triton requires at least one version under the ensemble model
folder, and object storage does not preserve empty directories.

Open the notebook in **Explorer**, select the kernel and choose **Run All**.

```text
export_distilbert_squad_to_tensorrt.ipynb
```

This writes:

```text
distilbert_squad.onnx
distilbert_squad_trt/1/model.plan
preprocess/1/tokenizer/
```

The notebook uses `trtexec` from the Triton image. Keep the same image for
build and deploy:

```text
nvcr.io/nvidia/tritonserver:26.06-py3
```

## 3. Deploy

Use these deployment settings with the [code-server deployment form](../../README.md#deployment-screenshots).

| Field | Value |
| --- | --- |
| Triton image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| Resources → GPU count | At least `1`; `distilbert_squad_trt/config.pbtxt` uses `KIND_GPU` |
| Extra Python Packages | `transformers==4.53.0` |

1. In code-server **Explorer**, right-click the repository folder containing
   the ensemble and all its step folders.
2. Select **Triton Control: Deploy Model Repository** from the context menu.
3. Enter the **Deployment name** and **Triton image**. Choose the **S3 profile**
   and **Repository prefix**. Check **S3 upload target** before continuing.
4. Expand **Resources** and set **GPU count** as shown above.
   Enter the listed dependencies under **Extra Python Packages**, one per line.
5. Select **Upload and Deploy** for the whole ensemble repository.

Run inference against `distilbert_squad_pipeline`, not the internal child
models.

## 4. Test Inference

This example includes `request.json`, a small Triton HTTP inference payload
with the `QUESTION` and `CONTEXT` inputs used by this model.

Use the Triton Control instance inference view first:

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `distilbert_squad_pipeline` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste the contents of `request.json` into **JSON Body**.
5. Click **Send / Infer** and read **Response**.

For terminal testing, replace `localhost:8000` with the instance HTTP endpoint
unless you are port-forwarding it locally.

Send the included request file with curl:

```bash
curl -X POST "http://localhost:8000/v2/models/distilbert_squad_pipeline/infer" \
  -H "Content-Type: application/json" \
  --data-binary @request.json
```

The response contains `ANSWER` and `SCORE`.

## Optional Python Client

The Python client also calls the deployed Triton instance. Change the client URL
if your instance is not reachable at `localhost:8000`.

```bash
pip install tritonclient[http] numpy
python infer_client.py --url localhost:8000
```
