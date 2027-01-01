# Production import reference

For routine imports and deployments, see [Import a published model](production-import.md).

## Community permissions

Upgrade the serving worker and its namespace Role together. Scaling requires
`patch` on `deployments/scale`. Stopping requires `delete` on `services`.
The hub manages Ingress routes and Traefik middleware in the serving namespace.
It can create Basic Auth Secrets. It only needs read access to a named TLS Secret if configured.

For external access, set `tritonDeployments.ingressEnabled` and `baseDomain`.
Point wildcard DNS at Traefik. Configure `certManagerClusterIssuer` or provide
`ingressTlsSecretName` in the serving namespace. Basic Auth requires HTTPS
and applies to the external route only.

## Link a breaking API change

In Dev, link the previous handoff and select **Apps need an update to use this version**.
The MLflow adapter accepts `breaking_api_change: true` and the previous
handoff UUID in `previous_handoff_id`. An exact `lineage.previous_serving_model`
selects the most recent visible revision for the installation and pinned
model URI when all matches share one API target. Otherwise select the
predecessor explicitly. MLflow version numbers alone cannot identify an API.

Verify **Previous handoff** in the Engineering queue. Publish to the same
destination, metadata location and target. The release records the change
under `advanced.lineage.handoff`.

## Enroll the existing Deployment once

The UI shows the group name. Deployment annotations use its stable target key, even after a rename. Grant at least two active members
access to its profiles. One imports the release and a different member approves.
Check access to the metadata, model storage and any registry profiles for both.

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

For monitoring, grant the hub read access to the enrolled Deployment, ReplicaSets,
pods, pod logs and metrics. Keep the enrollment annotations in place.
Outside Helm, set the same `TRITON_ROLLOUT_TARGETS_FILE` for the worker and hub.
Names in `targets.json` remain reserved even if Kubernetes is unavailable.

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

The file inventory determines the S3 folder. The candidate checksum also
covers origin and preparation history. The release ID includes the selected
runtime or validation run, resource settings and publication destination.
Triton Control verifies the reconstructed lineage against
`advanced.lineageChecksum`.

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
