# Publish a model

## From the task workspace

1. Choose **Publish model** from the Command Palette for a saved candidate, or right-click a model folder under **Conversion**.
2. Select the image that should run in production. If the task has no publish destination yet, choose one.
3. Enter CPU, RAM and GPU count per replica. Use **0 GPUs** for CPU-only serving. If validation is required, the model must pass with this image and these resources.
4. After publication, choose **Copy release link**. You can also find the link in the task history.

**Model files go to production S3.** Local files over 5 GiB use multipart upload. For saved candidates, the backend reads the recorded S3 versions through a development profile. Existing files are checked by size and SHA-256. If S3 has no full-file checksum, the backend reads the file to verify it.

**Release metadata goes to S3 or Git**, as configured in the destination. Triton loads the selected models from S3. The pod becomes ready when the released model versions are ready.

For a breaking API change, link the previous handoff and select **Apps need an update to use this version**.
Keep the same publish destination. Follow [Update an existing endpoint](production-import.md#update-an-existing-endpoint)
to import, approve and roll back a release.

## Add a publish destination (admin)

1. In **S3 Profiles**, create a **Publication only** profile for the production model bucket.
2. Open **Settings → Publish destinations → Add destination**. Enter a name, select the team and choose the S3 profile.
3. Optionally enter an **Endpoint name** such as `iris-live`. Prod suggests this name for new endpoints and supplies its own domain.
4. Under **Release metadata**, choose S3 or a saved Git profile and branch. Click **Save destination** to test access.

For an unversioned bucket, clear **Require bucket versioning**. Give the serving image read-only access to the published model folder.

## Publish from the CLI

If you already have a release bundle in `./frozen` and transfer limits in `budgets.json`, publish to the task’s saved destination with:

```sh
triton-publish-release ./frozen --limits budgets.json \
  task "$TASK_ID" --model-profile models-writer --metadata-profile metadata-writer
```

Set `TRITON_CONTROL_URL` and `TRITON_CONTROL_TOKEN` for task access. Configure the S3 profiles on the machine running the command, plus Git credentials if the destination uses Git.
