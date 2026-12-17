# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, open **Models → Import model** and choose the catalog group before pasting the Git or S3 link. Admins can enter a new group name or select a group configured for independent approval. You don’t need to enter any IDs.
3. Triton Control checks the metadata, model files and image using saved profiles. If prompted, enter read-only credentials and choose **Save and check access**.
4. Review the model and choose **Import release**. This adds it to the catalog without starting a workload.

Two S3 buckets on the same endpoint can use different credentials. Check the bucket shown before saving.

Members can add profiles to catalog groups they can access. Other members of that group can reuse them without seeing passwords. Manage saved profiles under **S3 Profiles** or **Git Profiles**. If the container image requires credentials, enter them during import. Update saved credentials in **Models → Container image access**. Choose **Model files** when an S3 profile should only read model storage. Admins can grant access by name under **Manage access**.

**Test connection** checks repository access for Git and prefix listing for S3.
Import checks the actual release files. **Delete unused profile** is available
only to editors when no release or serving endpoint references that profile.

## Serve a model in Community

1. Open **Production → Models** and choose **Start serving** on a Direct S3 release.
2. Select a serving endpoint. For the first release, an administrator chooses
   **New endpoint**, names it, sets the replica count and selects users. Members
   can start, update and restore releases. Viewers can inspect the endpoint.
   Choose **Create endpoint** to save these settings without starting a pod.
3. Review the release, model versions, CPU, memory, GPUs and replicas. If Dev
   allowed publication without testing, the confirmation says so. Choose
   **Confirm start serving**.
4. Watch the endpoint under its catalog group for progress. Once ready, use the displayed
   in-cluster URL and version-specific inference path. A pod must report the
   exact published model versions before it can receive traffic.
5. To change versions, import the desired release and select **Update** or
   **Restore** on its card. With several matching endpoints choose **Start serving**
   first, then select the endpoint. Confirm the selected release. The Service
   keeps its address. Both versions need capacity until the replacement is
   ready. A failed preparation leaves the previous release in service.

The endpoint pins the catalog, release source, storage and registry profiles,
their revisions, and the exact image repository. Use a trusted publication
location and read-only credentials scoped to the published files. The serving
pod receives the storage credentials. Kubernetes uses private pull credentials
for image pulls. Protect published objects against changes after verification.
After a rotation, open **Models → Manage endpoint**. Check the endpoint, scope
and new revision, then choose **Approve profile revisions**. Future deployments
recheck release contents using the approved credentials. Existing pods keep
their original credentials until replaced.

Administrators can also change access or replica count here. **Stop serving**
removes the endpoint and workloads. Wait for **Stopped** before deleting an
endpoint. Deletion removes its serving history and retains imported releases.
Upgrade the worker and its namespace Role together. Scaling requires patch
on `deployments/scale` and stopping requires delete on `services`. The hub
continues to use read-only access in the Community serving namespace.

Use **Instances** for capacity, pod metrics and logs. Governed endpoints use
**Models** for independent review. To display their workloads, the hub needs read
access to the enrolled Deployment, ReplicaSets, pods, pod logs and pod metrics
in its namespace. The endpoint must retain its enrollment annotations. An update marked
as a breaking API change requires explicit confirmation.

Community follows Dev's test decision. It does not independently certify Dev
signatures or run model tests. Enterprise endpoints require their own workflow.

## Update an existing endpoint with independent approval

Targets listed in `targets.json` use **Review deployment**. Their names are
reserved for this workflow even when Kubernetes status is unavailable. The
Community worker reads only the target list from the rollout ConfigMap. If
running outside Helm, configure the same `TRITON_ROLLOUT_TARGETS_FILE` for
the hub and the worker.

Suppose the live API is v2. The successor is API v3, registered as version 1 under
a different MLflow model name. Keep the two version numbers separate.

1. In development, link the v2 handoff and select **Breaking API change**.
   With the MLflow adapter, send `breaking_api_change: true` and the previous
   handoff UUID in `previous_handoff_id`. An exact `lineage.previous_serving_model`
   selects the most recent visible revision matching the installation and
   pinned model URI when the matches share one API target. Choose explicitly
   if they belong to different API targets. The version
   number alone cannot identify the previous API.
2. Check **Previous handoff** in the Engineering queue. Publish with the same
   destination, metadata location and target. A linked handoff inherits the
   original task's default target when no target name is configured. The release
   records the handoff revision, API change and MLflow origin under
   `advanced.lineage.handoff`. The previous publication at the target supplies
   `previousRelease`. Publishing alone leaves the running Deployment unchanged.
3. In production, import the link into the same target as v2. Both the live and
   proposed releases need catalog entries. An administrator other than the v3
   importer opens **Review deployment** for v3, verifies the deployment name and
   both digests, accepts the breaking change, then chooses **Approve update**.
   The catalog marks a ready release **Live**. Review compares images, startup
   models and versions, CPU and RAM requests and limits, GPU counts and validation.
   The server rejects stale reviews and incomplete, cyclic or ambiguous histories.
   Import each intermediate publication into this target, even if it never ran.
   After v3 rolls back to v2, you can deploy v4 directly from v2 through the
   imported v3 record. A breaking change anywhere on that path requires consent.
4. Choose **Review deployment** again to check readiness. Kubernetes replaces
   the pod template using the Deployment's existing strategy. The Service,
   endpoint, replica count and selector stay in place. A rolling strategy can
   serve both APIs briefly. Use a dedicated Deployment with a Recreate strategy
   if clients cannot tolerate that overlap, and plan for downtime.
5. To revert, open **Review deployment** on an earlier ancestor in this target’s catalog and choose **Approve rollback**. The approver must differ from the
   importer of that entry. Rollback rechecks the old files, image, profiles and
   signed evidence. Expired evidence or revoked access blocks rollback.

### Enroll the existing Deployment once

The administrator configures one dedicated Triton Deployment per production
target. Import the verified live release first. Compare it with the running
workload before setting these annotations on the Deployment's own metadata.

| Annotation | Value |
| --- | --- |
| `triton-control/production-target` | Catalog target, for example `iris` |
| `triton-control/release-digest` | Full live catalog release digest including `sha256:` |

Grant the backend service account `get` and `patch` on that named Deployment
using a namespaced Role with `resourceNames` and a RoleBinding. The default
production chart grants no patch permission. The rollout replaces the whole
pod template and retains labels, named Triton ports, runtime class, tolerations,
affinity, priority class, topology spread constraints and compatible node selectors.
Conflicting OS or architecture selectors block approval. Use a dedicated
Deployment without custom sidecars or volumes that need to survive an update.

Set `app.rolloutConfigMap` to an administrator-managed ConfigMap with two files.
`policy.json` contains the installation's trusted GatePolicy with validation
issuer public keys and required checks. `targets.json` maps catalog targets to
local runtime settings. The chart mounts both files read-only in production.
Outside Helm set `TRITON_GATE_POLICY_FILE` and `TRITON_ROLLOUT_TARGETS_FILE`.

```json
{
  "iris": {
    "namespace": "serving",
    "deployment": "iris",
    "runtime": {
      "architecture": "amd64",
      "operatingSystem": "linux",
      "cpuModel": "example-cpu",
      "gpuCount": 0,
      "tritonVersion": "26.06"
    },
    "storage": {
      "bucket": "production",
      "prefix": "promoted",
      "endpoint": "https://models.example.org",
      "secret_name": "iris-model-reader"
    },
    "image_prefix": "nvcr.io/nvidia",
    "pull_secret": "registry-reader"
  }
}
```

Replace the example runtime with the exact validated hardware profile. Use
a read-only S3 Secret in the workload namespace with `AWS_ACCESS_KEY_ID` and
`AWS_SECRET_ACCESS_KEY`. The storage endpoint must match the import profile.
For a private CA set `storage.ca_secret_name` to a Secret with `ca.crt`.
Scope `image_prefix` to an exact repository or a registry namespace. A private
registry CA can be saved on its import profile. Configure trust separately on
the Kubernetes nodes for image pulls. Omit `pull_secret` for public images. Only direct S3 releases with signed,
current passing evidence can roll out. The catalog also accepts untested
releases for inspection. The last approval and predecessor are recorded on
the Deployment. Kubernetes audit logs provide longer-term change history.


## Where are the IDs and checksums stored?

New workspace releases keep the model settings and history in **one release JSON**. To find the original task, open `advanced.lineage.taskId`. You can read it directly.

| JSON field | What it tells you |
| --- | --- |
| `metadata.name` | Display name, such as `smollm-v1`. Several publications can share it. |
| `spec.models[].versions` | Versions of each model to load. |
| `spec.repository.uri` | S3 path. The last folder is the model files checksum. |
| `spec.image` | The part after `@` pins the exact Triton image. |
| `advanced.releaseId` | Which publication this is. |
| `advanced.lineageChecksum` | Verifies the complete history record. |

### Fields inside `advanced.lineage`

| Field | What it tells you |
| --- | --- |
| `taskId` | UUID of the task that published the model. |
| `candidateRecordId` | Which saved candidate the task used. A folder upload uses the model files checksum here. |
| `candidateChecksum` | Verifies the candidate’s files, origin and preparation history. |
| `sourceInstallationId` | Only shown when the candidate’s source differs from the publishing workspace. |
| `previousRelease` | The previous source (`installation_id`) and release ID (`record_id`). Omitted on the first release. |
| `schemaVersion` | Version of the history format. |

### IDs you may see during import

- **Git commit or S3 version ID** selects the exact release file to read.
- **Metadata hash** checks that the file stayed unchanged between preview and import.
- **Release digest** checks the full, normalized release. Triton Control uses this digest and the production target to detect duplicate imports.

Keep the published artifacts alongside the release. Triton Control reads the file inventory, object versions and validation evidence automatically.

## How are the IDs calculated?

### 1. Model files — What files belong to the model?

- Model weights.
- `config.pbtxt`.
- Other files the model needs.

The **model files checksum** combines each file’s path, size and checksum. It determines the last S3 folder name in `spec.repository.uri`.

### 2. Candidate — Where does the model come from?

- Model files checksum.
- Original model source.
- Preparation and conversion history.

Triton Control hashes this complete record to produce `advanced.lineage.candidateChecksum`.

### 3. Release — What should run?

- Candidate and Triton runtime image, or a successful validation run.
- Selected CPU, memory and GPU settings.
- Task, publication destination and release name.

`advanced.releaseId` identifies this publication. Changing only the Triton image keeps the model files checksum but changes the release ID.

### 4. Lineage — How was this release created?

- Release ID.
- Candidate reference and checksum.
- Runtime image.
- Previous release reference, if available.

Triton Control reconstructs this record using `advanced.lineage`, `advanced.releaseId` and `spec.image`, then verifies `advanced.lineageChecksum`. No separate lineage file is needed.

If preparation changes the model files, `advanced.preparedModelFilesChecksum` verifies the resulting files. The original checksum stays in the S3 path.

<details>
<summary>Exact calculation in Python</summary>

Use the `metadata`, `spec` and `advanced` sections of the release JSON and the original publication inputs. Keep each `sha256:` prefix unless the code removes it.

```python
import hashlib
import json

def checksum(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()

def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    return checksum(raw)
```

**Model files and candidate.** Supply the repository files as pairs of relative path and raw bytes. The candidate record is the complete published candidate JSON, including defaults and nulls.

```python
files = [{"path": path, "size": len(raw), "digest": checksum(raw)}
         for path, raw in model_files]
files.sort(key=lambda f: f["path"].encode("utf-8"))
inventory = digest({"schema_version": 1, "files": files})
s3_folder = inventory.removeprefix("sha256:")
assert candidate["output_inventory"] == inventory
candidate_digest = digest(candidate)
```

**Selection.** Use the task UUID with hyphens and the full pinned `spec.image`. A tested model uses the validation attempt ID. The VS Code extension sends `serving_resources` even when you accept the defaults. Include the extra hashing step whenever the publish request supplies that object.

```python
task_id = advanced["lineage"]["taskId"]
selection = attempt_id or digest([task_id, candidate_digest, spec["image"]])
if publish_request.get("serving_resources") is not None:
    selection = digest([selection, spec["resourcesPerReplica"]])
```

For a direct folder upload, replace the selection block above with this one. The upload uses `gpu_count` instead of `gpuCount`.

```python
task_id = advanced["lineage"]["taskId"]
resources = dict(spec["resourcesPerReplica"])
resources["gpu_count"] = resources.pop("gpuCount")
selection = digest([task_id, inventory, spec["image"], triton_release_branch, resources])
```

**Release and lineage.** The destination revision comes from the full publication plan, including the destination and both writer configurations. Use the plan as serialized by the publisher. The history checksum covers the expanded record, including the release ID and pinned image.

```python
handoff = advanced["lineage"].get("handoff")
if handoff is not None:
    # Compact metadata omits nulls. The original hashes include them.
    handoff = {"previous_handoff_id": None, "mlflow_origin": None, **handoff}
    selection = digest([selection, handoff])
destination_revision = digest(publication_plan)
fingerprint = digest([task_id, selection, destination_revision, metadata["name"]])
release_id = "r-" + fingerprint.removeprefix("sha256:")[:40]
assert release_id == advanced["releaseId"]

history = advanced["lineage"]
source = history.get("sourceInstallationId", "workspace-" + task_id)
record = {
    "schema_version": history["schemaVersion"],
    "origin": {"installation_id": source, "record_id": release_id},
    "candidate": {"installation_id": source, "record_id": history["candidateRecordId"]},
    "candidate_digest": history["candidateChecksum"],
    "runtime_image": spec["image"],
    "replaces_release": history.get("previousRelease"),
}
if handoff is not None:
    record["handoff"] = handoff
if "sourceInstallationId" in history:
    record["task_id"] = task_id
assert digest(record) == advanced["lineageChecksum"]
```

</details>

## Run the rollout test on Minikube

Use the `minikube` context with the Triton image pinned in
`tests/rollout_publication.py` cached on the node. Provide a disposable S3
service supporting versioning and reachable over HTTPS from host and pods.
Export `CANDIDATE_IMPORT_TEST_S3_ENDPOINT`, `AWS_CA_BUNDLE` (PEM file),
`AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. Use test credentials only.
The test creates a unique bucket on that service and deletes its temporary
Kubernetes namespace on exit. Discard the S3 service and its data afterward.

From `triton-backend` with the backend dependencies installed, run

```sh
RUN_MINIKUBE_ROLLOUT=1 python -m unittest -v tests.test_rollout_minikube
```

The test publishes CPU models, imports them through the production API and
checks the live catalog and inference through one Service for v2 → v3 → v2 → v4.
It signs synthetic validation reports with a temporary key. It checks the
cached image digest in place of contacting the external registry.
