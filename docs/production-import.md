# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, open **Models → Import model** and paste the full Git or S3 link. Choose a target if prompted. You don’t need to enter any IDs.
3. Triton Control checks the metadata, model files and image using saved profiles. If prompted, enter read-only credentials and choose **Save and check access**.
4. Review the model and choose **Import release**. This adds it to the catalog without starting a workload.

Two S3 buckets on the same endpoint can use different credentials. Check the bucket shown before saving.

Members can add profiles to targets they can access. Other members of that target can reuse them without seeing passwords. Manage saved profiles under **S3 Profiles** or **Git Profiles**. Admins can grant access by name under **Manage access**.

## Serve a model in Community

1. Open **Production → Models** and choose **Start serving** on a Direct S3 release.
2. Select a serving target. For the first release, an administrator chooses
   **New target**, names it, sets the replica count and selects users. Members
   can start, update and restore releases. Viewers can inspect the target.
   Choose **Create target** to save these settings without starting a pod.
3. Review the release, model versions, CPU, memory, GPUs and replicas. If Dev
   allowed publication without testing, the confirmation says so. Choose
   **Confirm start serving**.
4. Watch **Serving targets** for progress. Once ready, use the displayed
   in-cluster URL and version-specific inference path. A pod must report the
   exact published model versions before it can receive traffic.
5. To change versions, import the desired release and select **Update** or
   **Restore** on its card. With several matching targets choose **Start serving**
   first, then select the target. Confirm the selected release. The Service
   keeps its address. Both versions need capacity until the replacement is
   ready. A failed preparation leaves the previous release in service.

The target pins the catalog, release source, storage and registry profiles,
their revisions, and the exact image repository. Use a trusted publication
location and read-only credentials scoped to the published files. The serving
pod receives the storage credentials. Kubernetes uses private pull credentials
for image pulls. Protect published objects against changes after verification.
If a profile changes, review its permissions before enrolling a new target.
Community follows Dev's test decision. It does not independently certify Dev
signatures or run model tests. Enterprise targets require their own workflow.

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
if "sourceInstallationId" in history:
    record["task_id"] = task_id
assert digest(record) == advanced["lineageChecksum"]
```

</details>
