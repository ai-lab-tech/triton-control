# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, open **Models → Import model** and paste the full Git or S3 link. Choose a target if prompted. You don’t need to enter any IDs.
3. Triton Control checks the metadata, model files and image using saved profiles. If prompted, enter read-only credentials and choose **Save and check access**.
4. Review the model and choose **Import release**. This adds it to the catalog without starting a workload.

Two S3 buckets on the same endpoint can use different credentials. Check the bucket shown before saving.

Members can add profiles to targets they can access. Other members of that target can reuse them without seeing passwords. Manage saved profiles under **S3 Profiles** or **Git Profiles**. Admins can grant access by name under **Manage access**.

## What do the IDs mean?

A name like `smollm-v1` shows the model and version. Two releases can share that name.

- `advanced.release` identifies one publication. Changing the Triton image or destination can change this ID.
- `advanced.lineageDigest` checks the file that records the model’s origin and preparation.

The final S3 folder name is the checksum of the model file list. Triton Control verifies the files automatically. Open **Advanced details** to see the full paths and hashes.
