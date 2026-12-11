# Publish a model

## From the task workspace

1. Right-click the model folder under **Conversion** and choose **Publish model**.
2. Select the image that should run in production. If the task has no publish destination yet, choose one.
3. Enter CPU, RAM and GPU count per replica. Use **0 GPUs** for CPU-only serving. If validation is required, the model must pass with this image and these resources.
4. After publication, choose **Copy release link**. You can also find the link in the task history.

**Model files go to production S3.** The workspace uploads missing files directly (up to 5 GiB per file). It skips files with the same size and SHA-256 checksum. If either differs or the checksum is missing, publication stops and names the file.

**Release metadata goes to S3 or Git**, as configured in the destination. The backend receives only metadata. Triton reads the model from production S3 when it starts.

## Add a publish destination (admin)

1. In **S3 Profiles**, create a **Publication only** profile for the production model bucket.
2. Open **Settings → Publish destinations → Add destination**. Enter a name, select the team and choose the S3 profile.
3. Under **Release metadata**, choose S3 or a saved Git profile and branch. Click **Save destination** to test access.

For an unversioned bucket, clear **Require bucket versioning**. Give the serving image read-only access to the published model folder.

## Publish from the CLI

If you already have a release bundle in `./frozen` and transfer limits in `budgets.json`, publish to the task’s saved destination with:

```sh
triton-publish-release ./frozen --limits budgets.json \
  task "$TASK_ID" --model-profile models-writer --metadata-profile metadata-writer
```

Set `TRITON_CONTROL_URL` and `TRITON_CONTROL_TOKEN` for task access. Configure the S3 profiles on the machine running the command, plus Git credentials if the destination uses Git.
