# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, open **Models → Import model** and paste the full Git or S3 link. Choose a target if prompted. You don’t need to enter any IDs.
3. Triton Control checks the metadata, model files and image using saved profiles. If prompted, enter read-only credentials and choose **Save and check access**.
4. Review the model and choose **Import release**. This adds it to the catalog without starting a workload.

Two S3 buckets on the same endpoint can use different credentials. Check the bucket shown before saving.

Members can add profiles to targets they can access. Other members of that target can reuse them without seeing passwords. Manage saved profiles under **S3 Profiles** or **Git Profiles**. Admins can grant access by name under **Manage access**.

## What do the IDs mean?

- `inventoryDigest` checks the model files, including weights and `config.pbtxt`.
- `candidate_digest` checks the record of those files, where they came from and how they were prepared.
- `metadata.release` identifies a published release. The same files can have a new release ID if you change the Triton image or publish to a different destination.

`resourcesPerReplica` tells you how much CPU, memory and GPU each running copy needs. For example, one copy of `smollm` might need 1 CPU, 1 GiB of memory and 1 GPU.
