# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, open **Models → Import model** and paste the full Git or S3 link. Choose a target if prompted. You don’t need to enter any IDs.
3. Triton Control checks the metadata, model files and image using saved profiles. If prompted, enter read-only credentials and choose **Save and check access**.
4. Review the model and choose **Import release**. This adds it to the catalog without starting a workload.

Two S3 buckets on the same endpoint can use different credentials. Check the bucket shown before saving.

Members can add profiles to targets they can access. Other members of that target can reuse them without seeing passwords. Manage saved profiles under **S3 Profiles** or **Git Profiles**. Admins can grant access by name under **Manage access**.

## How are the IDs calculated?

For `smollm-v1`, changing only the Triton image keeps the model files checksum but changes the release ID and lineage checksum.

| JSON field | How Triton Control generates it |
| --- | --- |
| `spec.repository.uri` | Uses the model files checksum as the last S3 folder name. Each file contributes its relative path, byte count and SHA-256 checksum. |
| `candidate_digest` in the lineage file | Hashes the complete candidate record, including the model files checksum, origin and preparation steps. |
| `advanced.releaseId` | Hashes the task ID, selection, destination revision and `metadata.name`, in that order. Keeps the first 40 hexadecimal digits and adds `r-` in front. |
| `advanced.lineageFileChecksum` | Hashes the exact bytes of the lineage file, which includes the release ID, candidate reference, candidate digest, Triton image and previous release reference. |

<details>
<summary>Exact calculation in Python</summary>

The release JSON alone is insufficient to reproduce every ID. Use the original publication inputs. Keep each `sha256:` prefix unless the code removes it.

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

**Selection.** Use the task UUID with hyphens and the full pinned `spec.image`. A tested model uses the validation attempt ID. Only explicitly selected resources add another hashing step.

```python
selection = attempt_id or digest([task_id, candidate_digest, spec["image"]])
if resources_explicitly_selected:
    selection = digest([selection, spec["resourcesPerReplica"]])
```

For a direct folder upload, replace the selection block above with this one. The upload uses `gpu_count` instead of `gpuCount`.

```python
resources = dict(spec["resourcesPerReplica"])
resources["gpu_count"] = resources.pop("gpuCount")
selection = digest([task_id, inventory, spec["image"], triton_release_branch, resources])
```

**Release and lineage.** The destination revision comes from the full publication plan, including the destination and both writer configurations. Use the plan as serialized by the publisher. The release ID goes into the lineage file before that file is hashed.

```python
destination_revision = digest(publication_plan)
fingerprint = digest([task_id, selection, destination_revision, metadata["name"]])
release_id = "r-" + fingerprint.removeprefix("sha256:")[:40]
lineage_file_checksum = checksum(lineage_file_bytes)
```

</details>
