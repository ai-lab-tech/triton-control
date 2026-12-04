#!/usr/bin/env bash
# Run only against the disposable smoke database and backend.
set -euo pipefail
export PUBLISH_FIXTURE_CERTS
PUBLISH_FIXTURE_CERTS=$(mktemp -d)
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=localhost' \
  -addext 'subjectAltName=IP:127.0.0.1,DNS:localhost' \
  -keyout "$PUBLISH_FIXTURE_CERTS/private.key" -out "$PUBLISH_FIXTURE_CERTS/public.crt"
export PUBLISH_TEST_S3_ENDPOINT=https://127.0.0.1:19892
export PUBLISH_TEST_GIT_REPOSITORY=https://127.0.0.1:19891/group/repo.git
export PUBLISH_TEST_TEAM
export PUBLISH_TEST_TASK_ID PUBLISH_TEST_S3_KEY PUBLISH_TEST_S3_SECRET PUBLISH_TEST_GIT_TOKEN
PUBLISH_TEST_TASK_ID=$(python -c 'from uuid import uuid4; print(uuid4())')
PUBLISH_TEST_TEAM="Publication smoke ${PUBLISH_TEST_TASK_ID}"
PUBLISH_TEST_S3_KEY=$(openssl rand -hex 10)
PUBLISH_TEST_S3_SECRET=$(openssl rand -hex 24)
PUBLISH_TEST_GIT_TOKEN=$(openssl rand -hex 24)
cleanup() {
  if [[ -f "$PUBLISH_FIXTURE_CERTS/git.pid" ]]; then kill "$(cat "$PUBLISH_FIXTURE_CERTS/git.pid")" || true; fi
  if [[ -s "$PUBLISH_FIXTURE_CERTS/container" ]]; then docker stop "$(cat "$PUBLISH_FIXTURE_CERTS/container")" > /dev/null; fi
  rm -rf "$PUBLISH_FIXTURE_CERTS"
}
trap cleanup EXIT
storage_scripts=../triton-backend/scripts
# The image drops privileges to its own UID. Mount only the TLS pair, keeping
# its readable container copy inside the runner's private mktemp directory.
install -d -m 0755 "$PUBLISH_FIXTURE_CERTS/seaweed-tls"
install -m 0444 "$PUBLISH_FIXTURE_CERTS"/{public.crt,private.key} "$PUBLISH_FIXTURE_CERTS/seaweed-tls/"
AWS_ACCESS_KEY_ID="$PUBLISH_TEST_S3_KEY" AWS_SECRET_ACCESS_KEY="$PUBLISH_TEST_S3_SECRET" \
  docker run --rm -d -p 127.0.0.1:19892:9443 --tmpfs /data \
    -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY \
    -v "$PUBLISH_FIXTURE_CERTS/seaweed-tls:/certs:ro" \
    "$(cat "$storage_scripts/seaweedfs-image.txt")" mini -dir=/data \
    -ip=127.0.0.1 -ip.bind=0.0.0.0 -admin.ui=false -webdav=false -s3.autoCreateBucket=false \
    -s3.port.https=9443 -s3.cert.file=/certs/public.crt -s3.key.file=/certs/private.key \
    > "$PUBLISH_FIXTURE_CERTS/container"
nohup python e2e/fixtures/publication.py serve > "$PUBLISH_FIXTURE_CERTS/git.log" 2>&1 &
echo $! > "$PUBLISH_FIXTURE_CERTS/git.pid"
curl --fail --retry 20 --retry-connrefused --retry-delay 1 --cacert "$PUBLISH_FIXTURE_CERTS/public.crt" \
  -H "Authorization: Bearer $PUBLISH_TEST_GIT_TOKEN" https://127.0.0.1:19891/api/v4/projects/group%2Frepo
AWS_ACCESS_KEY_ID="$PUBLISH_TEST_S3_KEY" AWS_SECRET_ACCESS_KEY="$PUBLISH_TEST_S3_SECRET" \
  AWS_CA_BUNDLE="$PUBLISH_FIXTURE_CERTS/public.crt" \
  python "$storage_scripts/wait_s3.py" --endpoint "$PUBLISH_TEST_S3_ENDPOINT"
PYTHONPATH="../triton-backend${PYTHONPATH:+:$PYTHONPATH}" python e2e/fixtures/publication.py seed
export PUBLISH_TEST_CA_PEM
PUBLISH_TEST_CA_PEM=$(cat "$PUBLISH_FIXTURE_CERTS/public.crt")
"$@"
