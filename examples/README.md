# Examples

Examples cover model repositories, S3 uploads, and training workflows. Large
model artifacts are generally generated or downloaded using the example's
notebook or script. Follow its README for the required preparation.

## Use an Example

For training workflows, follow the dedicated instructions:

- [scikit-learn Iris training](workflows/sklearn-iris-training/README.md): run
  training through Argo Workflows and save the results to S3.
- [MLflow Iris autodeploy](workflows/mlflow-iris-autodeploy/README.md): train,
  log the model to MLflow, and deploy it from the training script.
- [MLflow Iris automatic versioning on log](workflows/mlflow-iris-auto-versioning-on-log/README.md):
  train Iris, automatically version Triton when logging and registering with
  `log_model`, then deploy it.
- [MLflow Iris automatic versioning on registration](workflows/mlflow-iris-auto-versioning-on-register/README.md):
  train and log Iris, automatically version Triton during a separate
  `register_model` call, then deploy it.

For uploads to an existing polling instance, follow
[Local Model Upload with S3 Polling](s3_upload/local-model-upload-s3-polling/README.md).

For model repository examples, use these steps:

1. Open **Development → Workspaces**. Use **Create personal workspace** if
   only task workspaces are listed. Enter the **Triton development image** and
   **Workspace storage** from the example. Set **Advanced Settings → Resources → GPU count**
   and select **Create Workspace**.
2. Select the **Ready** workspace under **Development → Workspaces** and click **Open in new tab**.
3. Copy or upload the example folder into `/workspace`. Alternatively, run
   **Triton Control: New Model Repository** and follow the example README's
   template and file-copy instructions.
4. Run the example's notebook or preparation script to create the model artifacts.
5. Review `config.pbtxt`.
6. In the code-server Explorer, right-click the model repository folder and select
   **Triton Control: Deploy Model Repository**.
7. Choose **S3 profile** and **Repository prefix**. Check **S3 upload target**.
   The extension appends the **Deployment name** to the prefix.
8. Set **Triton image** and **Resources** as shown in the example README.
9. Select **Upload and Deploy**, then test with the example request or client.

The Development workspace image is only the edit/build environment. The deploy
form selects the separate Triton image that serves the model.

Check each README for whether the code-server workspace needs a GPU. Most
examples only need CPU in code-server; GPU is usually needed on the deployed
Triton instance.

Open **Serving → Instances** and select **Details** on the deployment. In
**Overview → Models**, select **Infer** beside the **Ready** version. Check
the model and version in **Inference**, paste the example request into
**JSON Body**, then choose **Send / Infer**. Read the result under **Response**.

For terminal testing, replace `localhost:8000` or `localhost:8001` with the
instance HTTP or gRPC endpoint unless you are port-forwarding locally.

## Deployment screenshots

The screenshots show how to deploy [Qwen3 4B](vllm/qwen3-4b-instruct-vllm/README.md)
in Triton Control. Choose your own S3 profile and repository prefix. Use the
image, resources and model name from the example you're following.

In **Explorer**, right-click the folder containing `config.pbtxt` for a single
model. For an ensemble, select the common parent of all the model folders.

![Deploy Model Repository on the qwen3_4b_instruct folder in Explorer](screenshots/deploy-menu.png)

Check **S3 upload target**. The extension appends the deployment name to
your repository prefix, giving `s3://<bucket>/<repository-prefix>/<deployment-name>`.

![Deploy Triton Model Repository with the S3 profile and upload target](screenshots/repository-target.png)

Expand **Model control** and **Resources** before choosing **Upload and Deploy**.

![Load mode and GPU count in the code-server deployment form](screenshots/deployment-resources.png)

In **Serving → Instances → Details**, open **Overview**. The **Infer** button
sits on the same row as the model version and its **Ready** status.

![Version 1 of Qwen3 4B is ready for inference in the Models table](screenshots/instance-overview.png)

## Create Your Own Repository

Use the same plugin path for your own model:

1. In Triton Control, open **Development → Workspaces** and create the workspace with the
   image, storage, and GPU settings needed for your model work.
2. Select the **Ready** workspace under **Development → Workspaces** and click **Open in new tab**.
3. Right-click the destination in **Explorer** and select **Triton Control: New Model Repository**.
4. Choose **Single model** or **Ensemble pipeline**, enter the **Repository target
   folder name**, then choose the model template or pipeline.
5. Replace the generated placeholders with the real artifacts and config.
6. Right-click the repository folder in the code-server Explorer and select
   **Triton Control: Deploy Model Repository**.

For an already existing model repository, open it in `/workspace`, then
right-click it in the code-server Explorer and select **Triton Control: Deploy
Model Repository**.

## Examples

Examples are grouped by Triton backend or deployment pattern:

```text
python/
libtorch/
onnx/
tensorrt/
tensorrt_llm/
vllm/
s3_upload/
workflows/
```

| Path | Use | Backend |
| --- | --- | --- |
| [`tensorrt/yolov8n-object-detection-tensorrt-ensemble`](tensorrt/yolov8n-object-detection-tensorrt-ensemble/README.md) | YOLOv8 object detection optimized as a TensorRT plan | `ensemble`, `python`, `tensorrt_plan` |
| [`tensorrt/distilbert-squad-question-answering-tensorrt`](tensorrt/distilbert-squad-question-answering-tensorrt/README.md) | Text question answering optimized as a TensorRT plan | `ensemble`, `python`, `tensorrt_plan` |
| [`tensorrt_llm/qwen2.5-0.5b-instruct-trtllm`](tensorrt_llm/qwen2.5-0.5b-instruct-trtllm/README.md) | Small raw TensorRT-LLM backend smoke test | `tensorrtllm` |
| [`tensorrt_llm/qwen2.5-0.5b-instruct-llmapi-s3`](tensorrt_llm/qwen2.5-0.5b-instruct-llmapi-s3/README.md) | Small TensorRT-LLM LLM API smoke test via Triton S3 | `python`, TensorRT-LLM LLM API |
| [`tensorrt_llm/qwen2.5-0.5b-instruct-llmapi-engine-s3`](tensorrt_llm/qwen2.5-0.5b-instruct-llmapi-engine-s3/README.md) | Qwen2.5 engine saved through LLM API and served through native TensorRT-LLM backend via Triton S3 | `tensorrtllm`, TensorRT-LLM LLM API engine |
| [`tensorrt_llm/qwen3-30b-a3b-llmapi-s3`](tensorrt_llm/qwen3-30b-a3b-llmapi-s3/README.md) | Qwen3 30B A3B via TensorRT-LLM LLM API for 128 GB VRAM | `python`, TensorRT-LLM LLM API |
| [`vllm/phi3-mini-4k-instruct-vllm`](vllm/phi3-mini-4k-instruct-vllm/README.md) | Smaller vLLM LLM smoke test | `vllm` |
| [`vllm/qwen3-4b-instruct-vllm`](vllm/qwen3-4b-instruct-vllm/README.md) | Qwen3 4B LLM on a 16 GB GPU | `vllm` |
| [`vllm/qwen3-30b-a3b-vllm`](vllm/qwen3-30b-a3b-vllm/README.md) | Qwen3 30B A3B reasoning LLM for 128 GB VRAM | `vllm` |
| [`onnx/yolov8-object-detection-ensemble`](onnx/yolov8-object-detection-ensemble/README.md) | YOLOv8 image detection pipeline | `ensemble`, `python`, `onnxruntime_onnx` |
| [`libtorch/image-classification-ensemble`](libtorch/image-classification-ensemble/README.md) | Image preprocessing plus ResNet18 | `ensemble`, `python`, `pytorch_libtorch` |
| [`libtorch/distilbert-sentiment-gpu`](libtorch/distilbert-sentiment-gpu/README.md) | GPU sentiment classification | `pytorch_libtorch` |
| [`python/iris-classifier`](python/iris-classifier/README.md) | Small scikit-learn tabular classifier | `python` |
| [`s3_upload/local-model-upload-s3-polling`](s3_upload/local-model-upload-s3-polling/README.md) | Upload a model to an existing polling instance | `python` |
| [`workflows/sklearn-iris-training`](workflows/sklearn-iris-training/README.md) | Run scikit-learn training through Argo with S3-backed source and result artifacts | Training workflow |
| [`workflows/mlflow-iris-autodeploy`](workflows/mlflow-iris-autodeploy/README.md) | Train Iris, generate its Triton adapter, and deploy from one Python script | MLflow and Python workflow |
| [`workflows/mlflow-iris-auto-versioning-on-log`](workflows/mlflow-iris-auto-versioning-on-log/README.md) | Automatically version Triton via log_model registration and deploy Iris | MLflow versioning workflow |
| [`workflows/mlflow-iris-auto-versioning-on-register`](workflows/mlflow-iris-auto-versioning-on-register/README.md) | Automatically version Triton via separate register_model registration and deploy Iris | MLflow versioning workflow |

## Runtime Notes

- The Iris Python example uses `nvcr.io/nvidia/tritonserver:26.06-py3` plus
  the deploy form's **Extra Python Packages** field for its `requirements.txt` contents.
- PyTorch/ONNX examples in this folder serve with `nvcr.io/nvidia/tritonserver:26.06-py3`.
- TensorRT plan examples must build the plan on the same GPU class and with the
  same Triton image used for serving.
- TensorRT-LLM examples use `nvcr.io/nvidia/tritonserver:26.06-trtllm-python-py3`,
  including the LLM API examples that use a Python backend.
- vLLM examples use `nvcr.io/nvidia/tritonserver:26.06-vllm-python-py3`.
- Polling examples require the S3 Browser connection and Triton deployment
  repository prefix to point to the same S3 repository root.

## Example regression tests

The Iris automatic-versioning examples include Arrange–Act–Assert tests that train
real scikit-learn pipelines while mocking MLflow and deployment network calls.
Run in Python 3.12 with the examples' training dependencies installed:

```bash
python -m pip install numpy==2.2.6 pandas==2.3.3 scikit-learn==1.7.2
python -m unittest discover -s examples/workflows/tests -v
```

Backend CI runs these tests separately so training dependencies are not required
by the application backend. Live validation additionally requires MLflow, the
pinned plugin wheels, an S3 profile, and a Triton deployment environment.
