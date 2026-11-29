# From a registered Iris model to two tracked Triton conversions

Start with the [Iris automatic versioning on registration workflow](../mlflow-iris-auto-versioning-on-register/README.md). Its training step fits a StandardScaler and logistic regression, then prints a registered model URI such as `models:/automatic-triton-versions-register/3`. Use the actual name and numeric version from your completed run. The following steps reuse its fitted pipeline.

See the [illustrated walkthrough](walkthrough.md) to follow the live demo from code-server through task submission.

## Data scientist — create the engineering task

1. Open the completed training run and identify the Dev S3 profile and repository folder that backs its deployment. Select the folder containing the model subdirectory (the plugin packages it as `model_repository/<model-name>/<version>/artifact/MLmodel`). Record the registry URI and matching numeric Triton version.
2. Open **Development → Engineering queue → Submit model**. Choose **Triton repository folder**, select that S3 profile and enter the repository folder path relative to its profile prefix. Give the task a recognizable title such as **Compare Iris FP32 and FP16**. Ask the engineer to export both precisions and compare the ONNX file sizes. Click **Submit to engineering**. Triton Control captures the submitted object version and checksum. [Scientist handoffs](../../../docs/scientist-handoffs.md)

## ML engineer — claim the task and open its workspace

1. In **Engineering queue**, find the task and choose **Claim task**. Open the task details and copy its task ID from the URL.
2. Choose **Open task workspace**, select a CPU workspace with Python and access to Dev MLflow, and wait for it to become ready. Open the editor. The staged repository is under **Verified inputs (read-only)**. **Conversion (writable)** maps to `/workspace/conversion`. [Task workspaces](../../../docs/task-workspaces.md)
3. Copy [compare.ipynb](compare.ipynb) and its sibling [iris_conversion.py](iris_conversion.py) into the same workspace directory. In the notebook directory, prepare a Python kernel with the upstream training dependencies:

   ```sh
   uv venv --python 3.12 .venv
   uv pip install --python .venv/bin/python ipykernel mlflow==3.14.0 scikit-learn==1.7.2 numpy==2.2.6 pandas==2.3.3 cloudpickle==3.1.2 skops 'onnx>=1.16,<2'
   ```

4. Open the notebook in a Jupyter-capable editor and select the .venv Python kernel. Use the workspace's Dev MLflow connection. Run the three code cells in order:
   - **Load** the pipeline. In the first cell set the verified model directory, registry URI and claimed task ID to your actual values.
   - **Export FP32** and log its repository to Dev MLflow.
   - **Export FP16** and log its repository in a separate run.

Open **iris-engineering-handoff** in Dev MLflow and select the two runs for your task. Compare the precision and `onnx_bytes`, the size of each serialized ONNX file. Each run contains **Artifacts → triton → iris** with the Triton configuration and model. The writable workspace also keeps a copy under `/workspace/conversion/<run-id>/iris/`.
