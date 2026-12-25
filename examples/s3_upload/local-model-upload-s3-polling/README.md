# Local Host Model Upload to a Polling Triton Instance

This example starts with a Triton model repository that exists locally on your
host:

```text
local_breast_cancer_repository/breast_cancer_classifier
```

Create a polling Triton deployment with an S3 repository prefix, then upload the
local model folder into that running instance with the instance **S3 Browser**.
Triton loads the uploaded files from S3 by repository polling.

Do not use **Deploy Model Repository** for this walkthrough. Create the polling
instance first, then upload the existing model folder with the instance
**S3 Browser**.

## Model

- Model name: `breast_cancer_classifier`
- Backend: `python`
- Artifact: `local_breast_cancer_repository/breast_cancer_classifier/1/model.joblib`
- Input: `FEATURES`, `FP32`, shape `[30]`
- Outputs: `CLASS_ID` `[1]`, `PROBABILITIES` `[2]`

The bundled `model.joblib` was trained with scikit-learn 1.9.0. Use the same
version for training and serving. In **Advanced infrastructure → Extra Python
Packages**, enter one package per line.

```text
scikit-learn==1.9.0
joblib
```

## 1. Create the Polling Deployment

Open **Serving → Add deployment**. Enter a unique **Deployment name** and
choose the **S3 profile** under **Model repository (S3)**. Set **Repository
prefix** to an unused path. The prefix is the remote model repository root
where the instance S3 Browser will upload the local model files.

| Field | Value |
| --- | --- |
| Image | `nvcr.io/nvidia/tritonserver:26.06-py3` |
| S3 profile | Your saved profile with read and write access to the bucket |
| Repository prefix | An unused path, for example `models/breast-cancer` |
| Advanced infrastructure → Resources → GPU count | `0` |
| Enable vLLM / TensorRT-LLM model backend | Disabled |
| Advanced infrastructure → Model Control → Mode | Poll |
| Model Control → Polling interval | `30` |
| Advanced infrastructure → Extra Python Packages | `scikit-learn==1.9.0` and `joblib` |

Check **Serving repository** and select **Deploy**.

![Create a polling deployment with an S3 repository](screenshots/01-create-deployment-dev-profile.png)

Under **Serving → Instances**, select **Details** for your deployment.
Under **Settings → Model repository**, verify that the repository root
matches the bucket and prefix you chose when creating the deployment.

```text
s3://<bucket>/<repository-prefix>/
```

## 2. Prepare the Local Repository and Artifact

From this example directory, check the local model folder:

```text
local_breast_cancer_repository/breast_cancer_classifier
```

If the following file is missing, open [create_breast_cancer_classifier.ipynb](create_breast_cancer_classifier.ipynb)
in a fresh kernel. Run the install cell first, restart the kernel, then run the remaining cells.

```text
local_breast_cancer_repository/breast_cancer_classifier/1/model.joblib
```

If you run the notebook in a Triton Control code-server workspace, download or
otherwise copy the generated `breast_cancer_classifier` folder back to the local
host before uploading it with the instance **S3 Browser**.

## 3. Upload the Local Model Folder

In **Serving → Instances**, select **Details** on the polling instance.
Open **Settings** and select **Open S3 Browser** under **Model repository**.

![Model repository in Settings with the Open S3 Browser action](screenshots/open-s3-browser.png)

At the repository root, select **Upload Folder** and choose the following directory.

```text
local_breast_cancer_repository/breast_cancer_classifier
```

Check that the model folder sits directly under your repository prefix.

```text
s3://<bucket>/<repository-prefix>/
  breast_cancer_classifier/
    config.pbtxt
    1/
      model.py
      model.joblib
```

Do not upload the outer `local_breast_cancer_repository` folder.

![Upload the local model folder with the instance S3 Browser](screenshots/02-upload-folder-s3-browser.png)

## 4. Wait and Verify

Wait at least one polling interval. Open **Details → Overview** and check
that **Models** shows `breast_cancer_classifier` as **Ready**.

If it does not appear, check:

- `model.joblib` exists
- `config.pbtxt` was uploaded
- S3 does not contain an extra parent folder
- **Advanced infrastructure → Extra Python Packages** includes
  `scikit-learn==1.9.0` and `joblib`. If an existing deployment uses a different
  version, create a deployment with the pinned packages before uploading the model.

## 5. Test Inference

Use the Triton Control instance inference view first:

1. Open **Serving → Instances** and select **Details** on your deployment.
2. In **Overview → Models**, find `breast_cancer_classifier` and check that the
   version you want is **Ready**.
3. Select **Infer** on that row. In **Inference**, check the model and version.
4. Paste only the JSON from the curl command below into **JSON Body**.
5. Click **Send / Infer** and read **Response**.

![Run inference from Triton Control](screenshots/03-run-inference.png)

For terminal testing, replace `localhost:8000` with the instance HTTP endpoint
unless you are port-forwarding it locally.

```bash
curl -X POST "http://localhost:8000/v2/models/breast_cancer_classifier/infer" \
  -H "Content-Type: application/json" \
  -d '{
    "inputs": [
      {
        "name": "FEATURES",
        "shape": [1, 30],
        "datatype": "FP32",
        "data": [
          17.99, 10.38, 122.80, 1001.0, 0.11840,
          0.27760, 0.30010, 0.14710, 0.24190, 0.07871,
          1.0950, 0.9053, 8.589, 153.40, 0.006399,
          0.04904, 0.05373, 0.01587, 0.03003, 0.006193,
          25.38, 17.33, 184.60, 2019.0, 0.16220,
          0.66560, 0.71190, 0.26540, 0.46010, 0.11890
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

The Python client also calls the polling Triton instance. Change the client URL
if your instance is not reachable at `localhost:8000`.

```bash
pip install tritonclient[http] numpy
python infer_client.py --url localhost:8000
```
