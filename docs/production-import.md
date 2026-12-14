# Import a published model

1. In Dev, choose **Copy release link**.
2. In production, open **Models → Import model** and paste the full Git or S3 link. Choose a target if prompted. You don’t need to enter any IDs.
3. Triton Control checks the metadata, model files and image using saved profiles. If prompted, enter read-only credentials and choose **Save and check access**.
4. Review the model and choose **Import release**. This adds it to the catalog without starting a workload.

Two S3 buckets on the same endpoint can use different credentials. Check the bucket shown before saving.

Members can add profiles to targets they can access. Other members of that target can reuse them without seeing passwords. Manage saved profiles under **S3 Profiles** or **Git Profiles**. Admins can grant access by name under **Manage access**.

## How are the IDs calculated?

Suppose you publish `smollm-v1` twice and change only the Triton image. **The model files stay in the same S3 folder, but the release gets a new ID.**

Triton Control uses SHA-256 to calculate a checksum for each step.

1. **Model files.** The S3 folder name comes from each file’s path, size and checksum. Changing the weights or `config.pbtxt` changes the folder name.
2. **Candidate.** Triton Control combines that folder checksum with the model’s origin and preparation history to calculate `candidate_digest`.
3. **Release.** For a tested model, Triton Control starts with the test run ID. For an untested model, it starts with the task, candidate digest and Triton image. It then includes the destination settings, release name and any CPU, memory or GPU settings you selected to calculate `advanced.release`.
4. **History.** Triton Control records the release ID, candidate and image in a history file. Its checksum is `advanced.lineageDigest`.
