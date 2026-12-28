# Image Classification Ensemble

One public Triton endpoint that runs Python image preprocessing and then a
TorchScript ResNet18 classifier.

## Model

- Public model: `image_pipeline`
- Input: `IMAGE`, `UINT8`, shape `[224, 224, 3]`
- Output: `PROBABILITIES`, `FP32`, shape `[1000]`
- Backends: `ensemble`, `python`, `pytorch_libtorch`
- Artifact: `resnet18_libtorch/1/model.pt`

## 1. Create Development Workspace

Open **Development → Workspaces**. If you have only task workspaces, select
**Create personal workspace**. In the **Create Workspace** form, enter a
**Workspace name** and use the following settings.

| Field | Value |
| --- | --- |
| Triton development image | `nvcr.io/nvidia/pytorch:26.06-py3` |
| Use preinstalled code-server | Disabled |
| Workspace storage | At least `20Gi` |
| Advanced Settings → Resources → GPU count | `0` |

Select **Create Workspace**. Once the workspace is **Ready**, select its name
under **Development → Workspaces** and choose **Open in new tab** in the toolbar.

Use NVIDIA's PyTorch image for the workspace because the notebook exports a
TorchScript artifact with Python `torch` and `torchvision`. Do not install
`torch` or `torchvision` in the notebook when using this image. The deployment
step below still uses the Triton image because Triton serves the exported
artifact with the PyTorch/LibTorch backend.

## 2. Create the Repository and Artifact

Choose one path:

### Option A: Use the Example Repository

Copy `examples/libtorch/image-classification-ensemble` into `/workspace`.
Open `/workspace/image-classification-ensemble` in **Explorer**.

### Option B: Create the Structure with the Plugin

1. In code-server, right-click the destination in **Explorer** and choose
   **Triton Control: New Model Repository**.
2. Choose **Ensemble pipeline**.
3. Enter `model` for **Repository target folder name**.
4. Choose **Custom ordered pipeline**.
5. Enter `image_pipeline` as the ensemble model name.
6. Enter `2` as the number of steps.
7. Enter `preprocess` as the step 1 model name.
8. Choose **Python backend** as the step 1 backend.
9. Enter `resnet18_libtorch` as the step 2 model name.
10. Choose **PyTorch / LibTorch** as the step 2 backend.
11. Upload and replace this example's generated model files and `config.pbtxt`
    files in the generated repository.

Keep `image_pipeline/1/.keep` in the repository and upload it with the model
files. Triton requires at least one version under the ensemble model folder, and
object storage does not preserve empty directories.

Open the notebook in **Explorer**, select the kernel and choose **Run All**.

```text
create_resnet18_libtorch.ipynb
```

This writes:

```text
resnet18_libtorch/1/model.pt
```

## 3. Deploy

Use these deployment settings with the [code-server deployment form](../../README.md#deployment-screenshots).

| Field | Value |
| --- | --- |
| Triton image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| Resources → GPU count | `0`; this example does not force `KIND_GPU` |

1. In code-server **Explorer**, right-click the repository folder containing
   the ensemble and all its step folders.
2. Select **Triton Control: Deploy Model Repository** from the context menu.
3. Enter the **Deployment name** and **Triton image**. Choose the **S3 profile**
   and **Repository prefix**. Check **S3 upload target** before continuing.
4. Expand **Resources** and set **GPU count** as shown above.
5. Select **Upload and Deploy** for the whole ensemble repository.

Run inference against `image_pipeline`, not the internal child models.

## 4. Test Inference

Generate a small JSON request:

```bash
python make_curl_payload.py
```

Use the Triton Control instance inference view first:

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `image_pipeline` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste the contents of `request.json` into **JSON Body**.
5. Click **Send / Infer** and read **Response**.

For terminal testing, replace `localhost:8000` with the instance HTTP endpoint
unless you are port-forwarding it locally.

Send the same request with curl:

```bash
curl -X POST "http://localhost:8000/v2/models/image_pipeline/infer" \
  -H "Content-Type: application/json" \
  --data-binary @request.json
```

The response contains `PROBABILITIES` with shape `[1, 1000]`.

## Optional Python Client

The Python client also calls the deployed Triton instance. Change the client URL
if your instance is not reachable at `localhost:8000`.

```bash
pip install tritonclient[http] numpy
python infer_client.py --url localhost:8000
```
