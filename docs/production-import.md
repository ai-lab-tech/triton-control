# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, choose **+ Import model** in the left sidebar. Select a use case group and paste the Git or S3 link.
3. If prompted, check the repository or bucket, enter read-only credentials and choose **Save and check access**.
4. Review the release and choose **Import release**. Serving starts separately.

Under **Connections**, open **Git Profiles**, **S3 Profiles** or **Container Registries**.
Use **Import Profiles** for releases. **Global Profiles** appears only when global S3 profiles exist.
Production verifies registry access during model import.

New Git and S3 profiles are shared with the selected use case group. Members can reuse them without seeing secrets. Only the owner or an admin can edit them. For an existing restricted profile, an admin can select **Edit profile → Share with members**. Individual profile grants no longer apply.

**Revision 1** is the first saved version. Each save increments the revision.

**Test connection** checks profile access. Import also verifies the release files and image.

Production reads the source summary from the release itself. New workspace
releases can show the training score, who submitted and prepared the model,
the previous version, notes about changes to client requests, or a link to a
public pretrained model. **Advanced details** contains the original identifiers.
Production needs no MLflow installation or connection to Development. Older
releases keep their existing references. Upgrade the production app and serving
worker before importing releases with the new summary.

## Serve a model in Community

1. On a Direct S3 release, choose **Start serving**.
2. Select an instance. An admin can choose **New instance → Create instance** and assign it to a [use case group](user-management.md#production-use-cases).
3. Check the version and test results. Choose **Confirm start serving**. An authorized member or admin can start, update or restore a Community release directly, including one they imported.
4. Open **Instances → View details** for health, resources, logs and inference URLs.

To switch versions, choose **Update** or **Restore** on the desired release.
When the release history crosses a declared breaking change, review the warning
and confirm that existing clients can handle the change. This also applies when
restoring an earlier version. Keep intermediate releases in the group so the
history can be followed. Allow capacity for both versions until the new one is ready.

Under **Instances → Manage instance**, group members can scale or **Stop serving**. Stopping removes the pods for all models on that instance. Only admins can delete the instance and its history or remove legacy individual grants.

## Model access

1. As a use case member, open **Instances → View details → Settings → Edit endpoint**.
2. Choose **Cluster only** or **External access**. Check the address before saving.
3. For password protection, keep **Require basic authentication** checked, enter a username and password and choose **Save endpoint**.

Use **Change credentials** to replace the password. **Cluster only** removes the external address. Version changes keep the same address and login.

## Update an existing endpoint

For endpoints enrolled in the separate rollout workflow, one member imports the release and another member of the same use case approves it.

Import the live, intermediate and proposed releases into the same use case.

1. The second member opens **Review deployment**.
2. Check the deployment, release digests and any breaking API changes. Choose **Approve update**.
3. Check for **Live**. To revert, review an earlier release and choose **Approve rollback**.

Rolling updates can briefly serve both APIs. Use a Recreate strategy if overlap is unsafe
and plan for downtime. Rollback requires valid evidence and access to the earlier release.

See the [production import reference](production-import-reference.md) for deployment
enrollment, breaking changes, release checksums and Minikube tests.
