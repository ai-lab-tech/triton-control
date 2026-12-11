# Publish a frozen release

## Choose a destination in Development

1. In **S3 Profiles**, create a **Publication only** profile with a dedicated HTTPS publisher key. Open **Settings → Publish destinations → Add destination**. Enter a name, confirm the team and choose an **S3 profile** for the model files.
2. Under **Release metadata**, keep S3 or choose a saved Git profile and branch. Create GitHub or GitLab profiles under **Git Profiles** with the repository URL, token and optional private CA.
3. Choose **Save destination** to verify write access. In the task, open **Choose publish destination** and select a destination, then click **Save**. The task saves the selection and shows its name under **Assignment**. In a task workspace, click **Publish model**. On first use, choose a destination and confirm it. Later clicks reuse the saved destination. If a model needs a new test, **Validate and continue** resumes publication when it passes. Use **Copy release link** to share the published version. The task history retains the link.

Choosing a destination saves the task selection and previews the paths. Use the publisher's `task` command to resolve the current selection and check task access before transferring the release. Under **Storage folders**, set the optional **Release target name** to the name in the frozen target document (for example, `iris-classifier`). Reuse that name for subsequent versions. Workspace publication defaults to a task-specific target name. The CLI uses the target name in its frozen bundle.

On upgrade, S3 profiles previously linked to publication become publication-only. Revoke their old keys at the storage provider, replace them with dedicated publisher keys and remove old workflow secrets. Previously issued credentials remain usable until revoked.

Profiles in use show **Publish destination**. Rotate credentials under **S3 Profiles** or **Git Profiles → Update token**. Back up `S3_SECRET_ENCRYPTION_KEY` with the database.

The development Helm installation creates a persistent validation signing key when a validation namespace is configured. Back up the validation-signer Secret. The controller signs passing reports with a one-day validity. For installations outside Helm, mount a hex-encoded 32-byte Ed25519 seed at `TRITON_VALIDATION_SIGNING_KEY_FILE`. Production manages trust in the corresponding public key independently. The development S3 profile must grant access to the repository used by validation.

## Publisher requirements

- By default, enable versioning on destination buckets. To allow an unversioned destination, clear **Require bucket versioning** in its settings. Keep published objects available for the lifetime of the release. The reader verifies model files against their recorded checksums. Grant version-specific source reads and destination prefix writes. Allow deletion of disposable `.connection-test-*` versions in the metadata folder and model files' `models/` folder. Retain release versions for their deployment lifetime.
- The metadata probe checks reading and conditionally updating a temporary S3 object. Grant access to the release files and `target-<target-name>.json` separately when using object-specific policies.
- For Git, configure the publisher identity and allow temporary probe refs. The publication branch must permit direct updates and prevent deletion and force pushes. On GitHub, use repository rulesets for these restrictions. Classic branch protection is unsupported. If a ruleset-protected branch is missing from the suggestions, enter its name in **Publication branch**.
- Give Production read-only storage access and access to the digest-pinned runtime and materializer images.
- For workload identity, configure Helm's `publishWorkloadIdentity.enabled`, `endpoint` and `roleArn`. Otherwise set `PUBLISH_ROLE_ARN`, `PUBLISH_WEB_IDENTITY_TOKEN_FILE` and `PUBLISH_IDENTITY_S3_ENDPOINT`. Use a projected STS token and a prefix-scoped role. Set `workload_identity: true` on the API connection.

## Publish the frozen bundle

Place `release.json`, `target.json`, `plan.json`, `candidate.json`, `lineage.json` and `validation-archive.json` in `./frozen`. Include referenced inventories and any required `security.json`. Set `max_bytes`, `max_file_bytes` and `deadline_seconds` in `budgets.json`. Allow temporary space for source and prepared files.

For a selected task destination, set `TRITON_CONTROL_URL` to the HTTPS Control URL and `TRITON_CONTROL_TOKEN` to the authorized operator's API credential. Run from a publisher environment with access to the artifact storage and with Git credentials configured if the destination uses Git. The plan response contains connection settings. Configure writer credentials in the publisher environment. For different S3 credentials, supply an AWS profile for each client.

```sh
triton-publish-release ./frozen --limits budgets.json \
  task "$TASK_ID" --model-profile models-writer --metadata-profile metadata-writer
```

For standalone operator publication, specify the storage locations directly.

**Git metadata**

```sh
triton-publish-release ./frozen --limits budgets.json \
  --model-bucket production-models --model-prefix serving \
  git https://git.example.org/serving/releases.git proposed-releases
```

**S3 metadata**

```sh
triton-publish-release ./frozen --limits budgets.json \
  --model-bucket production-models --model-prefix serving \
  s3 production-metadata releases
```

Configure the reconciler's MetadataSource with `target-<target-name>.json`. To replace a target, pass `--previous-target sha256:…` before the provider, using the reviewed digest. Retry the same command after interruption.

The CLI verifies object versions and hashes, publishes the target last, and prints its digest. `receipt-<target-digest-without-prefix>.json` locates the plans and evidence. Production verifies trust and approval before deployment. For older releases without origin records, replay their frozen bundles before publishing new labels.
