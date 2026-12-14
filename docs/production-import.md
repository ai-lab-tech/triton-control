# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, open **Models → Import model** and paste the full Git or S3 link. Choose a target if prompted. You don’t need to enter any IDs.
3. Triton Control checks the metadata, model files and image using saved profiles. If prompted, enter read-only credentials and choose **Save and check access**.
4. Review the model and choose **Import release**. This adds it to the catalog without starting a workload.

Two S3 buckets on the same endpoint can use different credentials. Check the bucket shown before saving.

Members can add profiles to targets they can access. Other members of that target can reuse them without seeing passwords. Manage saved profiles under **S3 Profiles** or **Git Profiles**. Admins can grant access by name under **Manage access**.

## How are the IDs calculated?

For a workspace release like `smollm-v1`, `H` means SHA-256 of canonical JSON.

| Value | Calculation |
| --- | --- |
| S3 folder name | `H(file inventory sorted by path)` including file sizes and checksums |
| `candidate_digest` | `H(candidate record)` including the inventory hash, origin and preparation history |
| Untested selection | `H([task ID, candidate_digest, pinned Triton image])` |
| `advanced.release` | `r-` + first 40 hex digits of `H([task ID, selection, destination revision, release name])` |
| `advanced.lineageDigest` | SHA-256 of the lineage file containing the release ID, candidate reference, candidate digest and image |

For a tested model, the selection is the validation attempt ID. If you explicitly select CPU, memory and GPUs per copy, Triton Control uses `H([selection, resourcesPerReplica])` before calculating the release ID.

A direct folder upload uses `H([task ID, inventory hash, image, Triton release branch, resources])` as its selection.
