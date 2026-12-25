# YOLOv8 Object Detection Ensemble

Object detection pipeline served as one Triton ensemble:

```text
preprocess -> yolov8_onnx -> postprocess
```

## Model

- Model: YOLOv8n exported to ONNX
- Public model: `yolo_pipeline`
- Artifact: `yolov8_onnx/1/model.onnx`
- Backends: `ensemble`, `python`, `onnxruntime_onnx`
- Input: `IMAGE`, `UINT8`, shape `[640, 640, 3]`
- Outputs:
  - `BOXES`, shape `[N, 4]`
  - `SCORES`, shape `[N]`
  - `CLASS_IDS`, shape `[N]`

`model.onnx` is not committed. Create it with the notebook.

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

Copy `examples/onnx/yolov8-object-detection-ensemble` into `/workspace`.
Open `/workspace/yolov8-object-detection-ensemble` in **Explorer**.

### Option B: Create the Structure with the Plugin

1. In code-server, right-click the destination in **Explorer** and choose
   **Triton Control: New Model Repository**.
2. Choose **Ensemble pipeline**.
3. Enter `model` for **Repository target folder name**.
4. Choose **Custom ordered pipeline**.
5. Enter `yolo_pipeline` as the ensemble model name.
6. Enter `3` as the number of steps.
7. Enter `preprocess` as the step 1 model name.
8. Choose **Python backend** as the step 1 backend.
9. Enter `yolov8_onnx` as the step 2 model name.
10. Choose **ONNX Runtime** as the step 2 backend.
11. Enter `postprocess` as the step 3 model name.
12. Choose **Python backend** as the step 3 backend.
13. Upload and replace this example's generated model files and `config.pbtxt`
    files in the generated repository.

Keep `yolo_pipeline/1/.keep` in the repository and upload it with the model
files. Triton requires at least one version under the ensemble model folder, and
object storage does not preserve empty directories.

Open the notebook in **Explorer**, select the kernel and choose **Run All**.

```text
export_yolov8_to_onnx.ipynb
```

This writes:

```text
yolov8_onnx/1/model.onnx
```

## 3. CPU or GPU

The example defaults to GPU in `yolov8_onnx/config.pbtxt`:

```protobuf
kind: KIND_GPU
```

For CPU-only testing, change it to:

```protobuf
kind: KIND_CPU
```

## 4. Deploy

Use these deployment settings with the [code-server deployment form](../../README.md#deployment-screenshots).

| Field | Value |
| --- | --- |
| Triton image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| Resources → GPU count | At least `1` if you keep `KIND_GPU`; `0` if you changed ONNX to `KIND_CPU` |

1. In code-server **Explorer**, right-click the repository folder containing
   the ensemble and all its step folders.
2. Select **Triton Control: Deploy Model Repository** from the context menu.
3. Enter the **Deployment name** and **Triton image**. Choose the **S3 profile**
   and **Repository prefix**. Check **S3 upload target** before continuing.
4. Expand **Resources** and set **GPU count** as shown above.
5. Select **Upload and Deploy**.

## 5. Test Inference

Generate a request with a built-in test image:

```bash
python3 make_request_payload.py
```

This writes `request.json` next to `make_request_payload.py`.

Use the Triton Control instance inference view first:

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `yolo_pipeline` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste the contents of `request.json` into **JSON Body**.
5. Click **Send / Infer** and read **Response**.

For terminal testing, replace `localhost:8000` with the instance HTTP endpoint
unless you are port-forwarding it locally.

Send the same request with curl:

```bash
curl -X POST "http://localhost:8000/v2/models/yolo_pipeline/infer" \
  -H "Content-Type: application/json" \
  --data-binary @request.json
```

## 6. Capture the Experiment for Engineering

Use this capture to hand off the detector, including its preprocessing and
postprocessing, for evaluation on a reviewed set of street scenes. The
development deployment uses the weights already uploaded to S3. Keep large
artifacts there and select the source files you want engineering to review.

After running inference, change `yolov8_onnx/config.pbtxt` in the workspace, for
example by changing `KIND_GPU` to `KIND_CPU` for a proposed CPU deployment. Keep
the live experiment deployed while you capture the edited config.

For a serving handoff, open **Serving → Instances**, select **Details** on the
detector, and choose **Prepare for production**. In the **Submit model** form,
check **Instance** and **Served model and version**. Choose how engineering
should verify the model, then select **Submit**. Track the task under
**Development → Engineering queue**.

To capture the edited workspace files and Git metadata in a snapshot, send
the following JSON to `POST /api/instances/{instance_id}/preparation-requests`
with your authenticated session and a new `Idempotency-Key`. Replace the
deployment UID and generation with the values from
`GET /api/instances/{instance_id}/pods`. Use your actual workspace ID, adjust the
folder name if needed, and replace the commit placeholder with the output of
`git rev-parse HEAD` from the checkout that supplied the example.

```json
{
  "title": "Evaluate the YOLOv8 street-scene detector on CPU",
  "deployment_uid": "DEPLOYMENT-UID",
  "expected_generation": 1,
  "models": [
    {"name": "yolo_pipeline", "versions": ["1"]},
    {"name": "preprocess", "versions": ["1"]},
    {"name": "yolov8_onnx", "versions": ["1"]},
    {"name": "postprocess", "versions": ["1"]}
  ],
  "workspace": {
    "workspace_id": 7,
    "files": [
      "yolov8-object-detection-ensemble/README.md",
      "yolov8-object-detection-ensemble/yolov8_onnx/config.pbtxt"
    ]
  },
  "source": {
    "kind": "example",
    "repository": "github.com/ai-lab-tech/triton-control",
    "commit": "REPLACE_WITH_FULL_CHECKOUT_COMMIT",
    "project_path": "examples/onnx/yolov8-object-detection-ensemble",
    "workspace_model_root": "yolov8-object-detection-ensemble",
    "source_documents": ["yolov8-object-detection-ensemble/README.md"]
  },
  "expected_behavior": "Return boxes, confidence scores and class IDs for cars, bicycles and people.",
  "acceptance_criteria": "Measure per-class recall and p95 inference latency on a reviewed set of daytime and dusk street scenes."
}
```

Follow the returned operation URL and open the snapshot receipt once it
succeeds. The receipt inventories the S3 model files separately from the edited
config and lists `workspace_model_bytes_differ` for the edited config. The partial file selection also produces
`workspace_model_comparison_incomplete`.
Add any model card and license supplied with your weights to the workspace
selection and declare their paths in `source`. The preparation task tracks
missing provenance and evaluation inputs before the CPU configuration can be
validated. See the [snapshot capture guide](../../../docs/experiment-snapshots.md)
for other source types and recapture behavior.

## Optional Python Client

The Python client also calls the deployed Triton instance. Change the client URL
if your instance is not reachable at `localhost:8000`.

```bash
pip install tritonclient[http] pillow numpy
python infer_client.py path/to/image.jpg --url localhost:8000
```
