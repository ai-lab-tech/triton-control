# YOLOv8n Object Detection with TensorRT

Object detection pipeline served as one Triton ensemble with a TensorRT plan in
the middle:

```text
preprocess -> yolov8_trt -> postprocess
```

## Model

- Model: YOLOv8n exported to ONNX, then built as a TensorRT plan
- Public model: `yolov8_trt_pipeline`
- Artifact: `yolov8_trt/1/model.plan`
- Backends: `ensemble`, `python`, `tensorrt_plan`
- Input: `IMAGE`, `UINT8`, shape `[640, 640, 3]`
- Outputs:
  - `BOXES`, `FP32`, shape `[N, 4]`, normalized `[x1, y1, x2, y2]`
  - `SCORES`, `FP32`, shape `[N]`
  - `CLASS_IDS`, `INT64`, shape `[N]`

`model.plan` is not committed. Create it with the notebook.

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
python3 -m pip install notebook ipykernel
```

## 2. Create the Repository and Artifact

Choose one path:

### Option A: Use the Example Repository

Copy `examples/tensorrt/yolov8n-object-detection-tensorrt-ensemble` into `/workspace`.
Open `/workspace/yolov8n-object-detection-tensorrt-ensemble` in **Explorer**.

### Option B: Create the Structure with the Plugin

1. In code-server, right-click the destination in **Explorer** and choose
   **Triton Control: New Model Repository**.
2. Choose **Ensemble pipeline**, enter the **Repository target folder name**,
   then select **Python -> TensorRT -> Python**.
3. Use `yolov8_trt_pipeline` as the public ensemble model.
4. Use `preprocess`, `yolov8_trt`, and `postprocess` as the step names.
5. Replace the generated template configs with this example's `config.pbtxt`
   files, then copy the Python models, helper scripts, and notebook into the
   generated repository.

The plugin creates a starter structure. Its generated specs are placeholders;
for this example, the final tensor names, shapes, data types, and ensemble maps
must match the `config.pbtxt` files committed here.

Keep `yolov8_trt_pipeline/1/.keep` in the repository and upload it with the
model files. Triton requires at least one version under the ensemble model
folder, and object storage does not preserve empty directories.

Open the notebook in **Explorer**, select the kernel and choose **Run All**.

```text
export_yolov8_to_tensorrt.ipynb
```

This writes:

```text
yolov8n.onnx
yolov8_trt/1/model.plan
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
| Resources → GPU count | At least `1`; `yolov8_trt/config.pbtxt` uses `KIND_GPU` |

1. In code-server **Explorer**, right-click the repository folder containing
   the ensemble and all its step folders.
2. Select **Triton Control: Deploy Model Repository** from the context menu.
3. Enter the **Deployment name** and **Triton image**. Choose the **S3 profile**
   and **Repository prefix**. Check **S3 upload target** before continuing.
4. Expand **Resources** and set **GPU count** as shown above.
5. Select **Upload and Deploy** for the whole ensemble repository.

Run inference against `yolov8_trt_pipeline`, not the internal child models.

## 4. Test Inference

Generate `request.json`, the Triton HTTP inference payload used by the UI and
curl examples:

```bash
python3 make_request_payload.py
```

Without arguments, the script writes an all-black `640x640` smoke-test image.
That is enough to verify the endpoint path, although it will usually produce no
detections.

To test with a real image instead:

```bash
python3 -m pip install pillow numpy
python3 make_request_payload.py path/to/image.jpg
```

Use the Triton Control instance inference view first:

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `yolov8_trt_pipeline` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste the contents of `request.json` into **JSON Body**.
5. Click **Send / Infer** and read **Response**.

For terminal testing, replace `localhost:8000` with the instance HTTP endpoint
unless you are port-forwarding it locally.

Send the generated request file with curl:

```bash
curl -X POST "http://localhost:8000/v2/models/yolov8_trt_pipeline/infer" \
  -H "Content-Type: application/json" \
  --data-binary @request.json
```

## Optional Python Client

The Python client also calls the deployed Triton instance. Change the client URL
if your instance is not reachable at `localhost:8000`.

```bash
python3 -m pip install tritonclient[http] pillow numpy
python3 infer_client.py path/to/image.jpg --url localhost:8000
```
