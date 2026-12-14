# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, open **Models → Import model** and paste the full Git or S3 link. Choose a target if prompted. You don’t need to enter any IDs.
3. Triton Control checks the metadata, model files and image using saved profiles. If prompted, enter read-only credentials and choose **Save and check access**.
4. Review the model and choose **Import release**. This adds it to the catalog without starting a workload.

Two S3 buckets on the same endpoint can use different credentials. Check the bucket shown before saving.

Members can add profiles to targets they can access. Other members of that target can reuse them without seeing passwords. Manage saved profiles under **S3 Profiles** or **Git Profiles**. Admins can grant access by name under **Manage access**.

## How are the IDs calculated?

| JSON field | What it means |
| --- | --- |
| `spec.repository.uri` | The last folder in the S3 path is the **model files checksum**. It combines each file’s path, size and SHA-256 checksum. |
| `advanced.releaseId` | The **release ID** identifies one publication. It includes the task, model or test selection, destination settings and release name. |
| `advanced.lineageFileChecksum` | The **lineage file checksum** is the SHA-256 of the file that records the release ID, candidate and Triton image. |

Inside the lineage file, `candidate_digest` combines the model files checksum with the model’s origin and preparation history.

For an untested model, the selection combines the task ID, `candidate_digest` and `spec.image`. For a tested model, it uses the test run ID. Explicit CPU, memory and GPU choices in `spec.resourcesPerReplica` also affect the release ID.

**Example** — Change only the Triton image for `smollm-v1`. The model files checksum stays the same. The release ID and lineage file checksum change.
