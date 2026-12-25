# Train, Generate and Deploy Iris

A single `train.py` trains an Iris classifier, logs it with its generated Triton
files, then deploys the returned MLflow model URI:

```python
from mlflow_triton import sklearn

info = sklearn.log_model(
    fitted_pipeline,
    name="classifier",
    input_example=example_dataframe,
)
deployment = deploy_model(info.model_uri)
```

`sklearn.log_model()` comes from our [MLflow Triton plugin](https://github.com/ai-lab-tech/mlflow-plugin).
The `mlflow-triton` core generates the Triton files and logs the model to MLflow;
`mlflow-triton-control` adds deployment to Triton Control.

Use the included [train.py](train.py), which already defines `deploy_model()`.
Follow the steps below to upload the script and run the training and deployment.

## Prepare

1. In Triton Control, enable **MLflow** with an S3 artifact store and enable
   **Argo Workflows**.
2. Under **Development → Argo Workflows → Configure S3 Secrets**, link the S3 profile marked
   **MLflow artifact store**. Select the same marked profile in code-server when
   uploading `train.py`. Profiles are global; each user creates their own Argo link.

3. Follow [Create a Development Workspace](../sklearn-iris-training/README.md#1-create-a-development-workspace).
   Under **Development → Workspaces**, select the **Ready** workspace and choose **Open in new tab**.
   Create `/workspace/mlflow-iris-autodeploy/` and copy this example's
   [train.py](train.py) and [workflow.yaml](workflow.yaml) into it.
4. Follow [Upload the Training Script](../sklearn-iris-training/README.md#3-upload-the-training-script)
   to upload this example's `train.py` to
   `workflows/mlflow-iris-autodeploy/train.py`. Set the workflow's `s3-script-key`
   to that full S3 key, including any profile prefix.

The workflow installs the published `mlflow-triton==0.4.6` and
`mlflow-triton-control==0.4.6` wheels directly from PyPI.

## Run through Argo

In **code-server**, open `/workspace/mlflow-iris-autodeploy/workflow.yaml`
and edit these settings:

| Setting | Default |
| --- | --- |
| `metadata.name` | `mlflow-iris-autodeploy`; choose an unused workflow name |
| Parameter `deployment-name` | `iris-classifier`; choose an unused deployment name |
| Optional annotation `triton-control.ai/mlflow-s3-profile-name` | Only needed to select a profile when multiple profiles are linked |
| `s3-script-key` | Uploaded training script's full S3 key |
| `triton-image` | `nvcr.io/nvidia/tritonserver:26.10-py3` |

With exactly one of your S3 profiles linked under **Development → Argo Workflows → Configure S3
Secrets** in the workflow namespace, no profile annotation is needed. Triton
Control selects it automatically. The **MLflow artifact store** marker does not
override this selection.

**With multiple linked profiles, you must select one by name.** Add the annotation
to the existing `metadata` block in `workflow.yaml`. Replace `dev` with the name
of the profile marked **MLflow artifact store**:

```yaml
metadata:
  name: mlflow-iris-autodeploy
  annotations:
    triton-control.ai/mlflow-s3-profile-name: dev
```

Open **Development → Argo Workflows → Submit New Workflow → Edit using full workflow options**.
In **Manifest**, paste the entire edited `workflow.yaml`, including
`spec.arguments.parameters`, or select **Upload File**. Click **Create**.
See the [Argo submission screenshots](../sklearn-iris-training/README.md#6-submit-the-workflow).

The workflow has one **train** node that installs packages and runs `train.py`. Deployment
happens inside that script, not in a separate Argo step.

## Verify

Wait for **train → Succeeded**. The logs print the MLflow model URI and the ready
deployment. If deployment fails, the script and workflow fail.

In **Development → MLflow → Model training → Experiments**, search for
`triton-iris-autodeploy` and open the experiment.

![MLflow experiment list filtered to triton-iris-autodeploy](../../screenshots/mlflow-experiments.png)

Open your run and its logged model **classifier**. The model may open
in a new browser tab. On its **Artifacts** tab, expand `model_repository/classifier`:

```text
model_repository/classifier/
  config.pbtxt
  requirements.txt
  request.json
  validation.json
  1/model.py
  1/artifact/
```

Open **Serving → Instances** and select **Details** on your deployment.
In **Overview → Models**, select **Infer** on the **Ready** row for `classifier` v1. Use the name selected in the `deployment-name` parameter
(default: `iris-classifier`). Paste the generated `request.json` from MLflow into **JSON Body** and
click **Send / Infer**. It contains the four named Iris input tensors and the
correct output name. The unmodified example request returns `[0, 2]`.

## Run the same script in code-server

When creating the **Development** workspace, leave **Install MLflow** enabled.
MLflow and the MLflow Triton plugin use the configured workspace defaults, like HF Triton Builder.
Both plugins are available in the workspace's normal Python and the
**Python (Triton Control)** notebook kernel; no environment activation is needed.

In the code-server terminal, install this example's training dependencies:

```bash
cd /workspace/mlflow-iris-autodeploy
python3 -m pip install --user "numpy==1.26.4" "pandas==2.3.3" \
  "scikit-learn==1.7.2" "cloudpickle==3.1.2"
```

Use the name of the profile marked **MLflow artifact store** and a new deployment
name (replace `dev` below):

```bash
export TRITON_DEPLOYMENT_NAME="iris-classifier-manual"
export TRITON_CONTROL_S3_PROFILE_NAME="dev"
python3 train.py
```

The serving image defaults to `nvcr.io/nvidia/tritonserver:26.10-py3`; override it
with `TRITON_SERVING_IMAGE`. The deployment readiness timeout is 600 seconds.
Use a new deployment name for each run; the plugin creates deployments rather
than updating existing ones.

## S3 profile mismatch

If deployment reports `model_uri must name a model in the selected S3 profile bucket`,
compare the model's `s3://<bucket>/...` artifact path with the selected profile's
bucket. They must match. The profile must also point to the storage endpoint
containing those artifacts and have read access.

The **MLflow artifact store** marker identifies the current MLflow configuration.
Older experiments can still use a previous artifact location; changing the selected
profile does not move their artifacts.
