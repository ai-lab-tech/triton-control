# Iris demo walkthrough: training to engineering submission

Run the [registration workflow](../mlflow-iris-auto-versioning-on-register/README.md) in a development installation with Dev MLflow, Argo and a versioned S3 profile. Use the same S3 profile for the MLflow artifact store and the Argo repository link. The data scientist submits the task, then the assigned ML engineer converts it in the task workspace and compares both runs in Dev MLflow.

## 1. Prepare the files in code-server

Open a personal workspace under **Development → Workspaces**. Place the upstream [train.py](../mlflow-iris-auto-versioning-on-register/train.py) and [workflow.yaml](../mlflow-iris-auto-versioning-on-register/workflow.yaml) in the workspace. In the S3 Explorer, select the linked profile, open the destination folder and use **Upload…** to select train.py from the workspace. Its object key must match the workflow's s3-script-key parameter. See [workspace S3 actions](../../../docs/development-workspaces.md). In this demo the bucket is pr90 and the key is workflows/mlflow-iris-auto-versioning-on-register/train.py.

![Code-server showing the Iris training script and workflow file](screenshots/01-code-server-training.png)

## 2. Submit the Argo workflow

Under **Development → Argo Workflows → Configure S3 Secrets**, link the MLflow store's profile. Open **Submit New Workflow → Edit using full workflow options** and load the complete YAML. This installation has multiple linked profiles, so the demo adds this entry under metadata:

```yaml
annotations:
  triton-control.ai/mlflow-s3-profile-name: PR90 benchmark demo
```

Use the profile name from your installation. Keep the upstream parameters and submit the workflow once. A repeat in the same environment needs an unused workflow and deployment name.

![Argo submission editor with the demo manifest](screenshots/02-argo-submit.png)

Open the workflow details. Argo reads the training script from S3, runs it, and waits for the Triton deployment.

The recorded training run registered version 1 before its deployment hit a name conflict with a previous instance. After removing that instance, the Argo workflow `mlflow-iris-deploy-registered-version` ran the same serving step for `models:/automatic-triton-versions-register/1` and succeeded. Triton reported version 1 ready and returned class 0 for a sample Iris inference. The handoff and both conversions used this same registered model.

![Successful Argo workflow deploying the registered Iris version](screenshots/03-argo-workflow.png)

## 3. Identify the training run and registered model

In Dev MLflow open **Experiments → triton-iris-autodeploy** and select the run named for the workflow. Record the run ID from **Overview**, then open **Model metrics** to see the logged accuracy of 0.9333. The run overview reports **Failed** because the initial deployment hit the name conflict described above.

![MLflow Model metrics tab showing the logged training accuracy](screenshots/04-mlflow-training-run.png)

Open **Registered Models → automatic-triton-versions-register**. The clean demo produced version 1. A later training run can produce another registry version. Use the matching repository folder and numeric Triton version for that run.

![MLflow registered Iris model with version 1](screenshots/05-mlflow-registry.png)

## 4. Submit the model to engineering

Open **Development → Engineering queue → Submit model**. Choose **Triton repository folder**, select the Dev artifact profile and enter the folder containing the model directory. Use the object path relative to the profile prefix. For this run the verified values were:

| Field | Demo value |
| --- | --- |
| Handoff title | Iris workflow demo — compare ONNX FP32 and FP16 |
| S3 profile | PR90 benchmark demo |
| Registry version | models:/automatic-triton-versions-register/1 |
| Training run | 51eed6d65aed42c083c24d270676fe16 |
| Model object path | mlflow/1/models/m-ea33f563f1da4d869691bb29897749b0/artifacts/model_repository/ |

Use your run's object path on a new installation. Under this folder the demo has automatic-triton-versions-register/config.pbtxt and the numeric version directory.

![Handoff model source and S3 repository selection](screenshots/06-submit-source.png)

Enter the source registry URI and training run ID in **Expected behavior**. Under **Acceptance criteria**, request FP32 and FP16 ONNX packages with separate MLflow runs and file sizes. Click **Submit to engineering** once.

![Evaluation fields and Submit to engineering button](screenshots/07-submit-to-engineering.png)

Search for the title in **Engineering queue**. Before the engineer claims it, the row shows **Queued / Unassigned**. The dataset and baseline are optional for this conversion demo and appear as missing inputs.

![Submitted engineering task queued and unassigned](screenshots/08-queue-unassigned.png)

## 5. Claim the task and open its workspace

Open **Iris workflow demo — compare ONNX FP32 and FP16** from the queue. In the task's assignment card, choose **Claim task**.

![Unassigned Iris task with the Claim task action](screenshots/09-claim-task.png)

Check the assignee, then choose **Open task workspace**.

![Assigned Iris task with the workspace action](screenshots/10-task-assigned.png)

Choose a workspace image available on your cluster, leave GPU count at zero for this CPU example, and keep the recommended writable storage. Click **Create workspace**. The screenshot shows the local demo registry used in this installation.

![Workspace image, GPU count and writable storage before creation](screenshots/11-workspace-settings.png)

When the workspace is ready, open its editor. Expand **Verified inputs (read-only) → source → automatic-triton-versions-register → 1 → artifact**. This demo contains the native pipeline in model.skops and its MLflow descriptor in MLmodel. The model directory also contains config.pbtxt, open in the screenshot. **Conversion (writable)** is where the engineer can later create the FP32 and FP16 packages.

![Task workspace with verified Iris files and config.pbtxt open](screenshots/12-task-workspace-inputs.png)

## 6. Convert the verified model in the task notebook

Copy [compare.ipynb](compare.ipynb) and [iris_conversion.py](iris_conversion.py) into **Conversion (writable)**. Use the Python environment from the [example setup](README.md). In the first cell, enter the claimed task ID and verify the staged model path. This walkthrough used task `c12025bd-8723-4b3e-9117-327903c61fd4` and registry version `models:/automatic-triton-versions-register/1`. Execute the cells in order.

1. Load the local pipeline from **Verified inputs (read-only)**. The first output identifies the source version.

   ![Executed notebook cell loading the Iris model in the task workspace](screenshots/13-load-model.png)

2. Run the FP32 cell. It exports the Triton repository and logs the precision, ONNX file size and complete package to MLflow.

   ![FP32 conversion and tracking in the workspace notebook](screenshots/14-convert-fp32.png)

3. Run the FP16 cell with the same input. It creates its own repository and MLflow run. Re-running either conversion creates another run.

   ![FP16 conversion and tracking in the workspace notebook](screenshots/15-convert-fp16.png)

## 7. Compare the results in Dev MLflow

Choose **Model training → iris-engineering-handoff → Runs**. Select the checkboxes for the two runs linked to the same task, then click **Compare**.

![Both conversion runs in the experiment](screenshots/16-mlflow-conversion-runs.png)

| Run | Precision | ONNX file size |
| --- | --- | ---: |
| iris-onnx-fp32 | FP32 | 226 bytes |
| iris-onnx-fp16 | FP16 | 196 bytes |

![MLflow comparison with precision and ONNX file sizes](screenshots/17-mlflow-compare.png)

In either run, open **Artifacts → triton → iris** to inspect config.pbtxt and 1/model.onnx. Both packages were read back from MLflow. The size metric covers model.onnx alone.
