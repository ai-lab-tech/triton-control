# Import a published model into production

Start with a separate Community installation using the [production Helm preset](installation-policy.md).
Keep its `S3_SECRET_ENCRYPTION_KEY` stable across upgrades. The production database
holds encrypted read credentials and the catalog. No Dev database, writer credentials,
scheduler or deployment permissions are needed.

## Private Git metadata and private S3 model files

1. In Dev, publish the model and use **Copy release link**. In production, open
   **Models → Import model** as an administrator.
2. Under **Metadata read connection**, choose **Add connection**. Enter a local
   target name such as `iris-production`, a connection name, the Git HTTPS clone
   URL, a username and a read token. Keep the token out of the URL.
3. Save, then paste the published GitHub or GitLab link or choose **Browse releases**.
   Browsing reads the default branch and pins each choice to its commit.
4. Choose **Test connection**. Review the release, validation result, image digest,
   startup models, resources and S3 URI. A missing model connection or inaccessible
   image has its own diagnostic.
5. Under **Model storage read connection**, select or add a read-only S3 connection
   for the published bucket and prefix. Enter the HTTPS endpoint without a trailing
   slash. Set region, path-style addressing and a private PEM CA under **Advanced S3
   settings** if needed. A connection created here can only read model files.
6. For a private image, select or add **Registry pull access** for the registry
   HTTPS origin and repository prefix. Use pull-only credentials. Control verifies
   the pinned manifest digest and does not download the image layers.
7. Test again and choose **Import release**. The catalog records the release,
   origin, metadata hash, object versions and connection revisions. Import repeats
   the checks and reuses an existing entry for the same target and release digest.
   No workload starts or changes.

## Private S3 metadata

Select S3 when adding the metadata connection. Grant list access for browsing
and read access to the release, identity and referenced artifacts. Use a prefix
relative to the bucket, without leading or trailing slashes. Paste the published
`s3://bucket/prefix/release-iris.r1.json?versionId=…` link or browse the prefix.
Control pins the release content hash and retains the object version when present.

Leave the model connection unset to reuse the metadata connection if its bucket,
prefix and permissions cover the model files. Otherwise select a second S3
connection, which may use another account, endpoint or CA. Reuse the saved
registry connection for the same target and repository. Missing files, changed
bytes and failed image checks prevent import. A release marked `not_tested`
keeps that label. Catalog import does not approve it for serving.

## Access and troubleshooting

Only administrators can add or edit connections. Enter the permitted production
user IDs for each target-scoped connection. An empty list restricts it to admins.
Members need access to each connection they use. Viewers with a target grant
can inspect its entries. A configured local target policy further restricts user
access. Helm-owned source registrations remain under operator control.

Use **Edit or rotate** on the failing connection and retry in place. Leave both
credential fields empty to change only the grant list. Supply both fields again
when changing the endpoint or scope. The original secrets cannot be retrieved.

The production API uses `GET /api/models`, `PUT /api/models/bindings` and
`POST /api/models/browse`, `/api/models/test` and `/api/models/import`.
Pass the preview's `entry.link` and `entry.object.content_hash` as `link` and
`expected_hash` on import. All calls require interactive authentication.
