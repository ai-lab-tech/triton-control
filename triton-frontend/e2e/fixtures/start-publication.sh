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
docker run --rm -d -p 127.0.0.1:19892:9000 --tmpfs /data \
  -e MINIO_ROOT_USER="$PUBLISH_TEST_S3_KEY" -e MINIO_ROOT_PASSWORD="$PUBLISH_TEST_S3_SECRET" \
  -v "$PUBLISH_FIXTURE_CERTS:/certs:ro" \
  minio/minio@sha256:14cea493d9a34af32f524e538b8346cf79f3321eff8e708c1e2960462bd8936e \
  server --certs-dir /certs /data > "$PUBLISH_FIXTURE_CERTS/container"
nohup python e2e/fixtures/publication.py serve > "$PUBLISH_FIXTURE_CERTS/git.log" 2>&1 &
echo $! > "$PUBLISH_FIXTURE_CERTS/git.pid"
curl --fail --retry 20 --retry-connrefused --retry-delay 1 --cacert "$PUBLISH_FIXTURE_CERTS/public.crt" \
  -H "Authorization: Bearer $PUBLISH_TEST_GIT_TOKEN" https://127.0.0.1:19891/api/v4/projects/group%2Frepo
curl --fail --retry 20 --retry-connrefused --retry-delay 1 --cacert "$PUBLISH_FIXTURE_CERTS/public.crt" \
  "$PUBLISH_TEST_S3_ENDPOINT/minio/health/ready"
PYTHONPATH="../triton-backend${PYTHONPATH:+:$PYTHONPATH}" python e2e/fixtures/publication.py seed
export PUBLISH_TEST_CA_PEM
PUBLISH_TEST_CA_PEM=$(cat "$PUBLISH_FIXTURE_CERTS/public.crt")
"$@"
