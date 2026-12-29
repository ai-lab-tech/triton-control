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

1. Open **Connections → Publish Destinations → Add destination**. In **General**, enter a name and select the team. Optionally enter an endpoint name such as `iris-live`. Production supplies its own domain.
2. In **Model storage**, choose a publishing S3 profile or create one. You can also manage these profiles under **Connections → S3 Profiles → Publishing**. Development workspaces cannot access these credentials. For an unversioned bucket, open **Versioning policy** and clear **Require versioned model storage**.
3. In **Configuration**, store the deployment configuration alongside the model files, select another S3 profile or choose a Git profile and branch. **Create Git profile** saves a reusable profile without leaving the wizard.
4. In **Review**, verify both locations and select **Test connection**. **Save destination** also tests access before saving.

Select a saved destination to inspect its paths and team. Search by name, team or profile.
**Test destination** checks the saved configuration. Its latest result and time survive reloads.
Editing a linked profile clears the result. Testing an unsaved draft leaves the saved result unchanged.
S3 checks use temporary objects and cannot guarantee access to individual release files.
**Publishing policies** shows the destination's versioning rule and links to global model validation settings.

Give the serving image read-only access to the published model folder.

## Publish from the CLI

If you already have a release bundle in `./frozen` and transfer limits in `budgets.json`, publish to the task’s saved destination with:

```sh
triton-publish-release ./frozen --limits budgets.json \
  task "$TASK_ID" --model-profile models-writer --metadata-profile metadata-writer
```

Set `TRITON_CONTROL_URL` and `TRITON_CONTROL_TOKEN` for task access. Configure the S3 profiles on the machine running the command, plus Git credentials if the destination uses Git.
