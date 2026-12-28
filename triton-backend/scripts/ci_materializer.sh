#!/usr/bin/env bash
# An isolated registry is necessary: qualify the registry digest, not a local image ID.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"
cluster="materializer-${GITHUB_RUN_ID:-$$}"
registry="${cluster}-registry"
work=$(mktemp -d)
cleanup() {
  if [[ -n ${qualification_s3:-} ]]; then
    docker rm -f "$qualification_s3" >/dev/null 2>&1 || true
  fi
  kind delete cluster --name "$cluster" || true
  docker rm -f "$registry" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
: "${PYTHON_BASE_IMAGE:?Set a digest-pinned Python base image}"
if [[ ! "$PYTHON_BASE_IMAGE" =~ @sha256:[0-9a-f]{64}$ ]]; then
  echo 'Python base image must be pinned by registry digest' >&2
  exit 1
fi
docker run -d --restart=no -p 127.0.0.1:5001:5000 --name "$registry" mirror.gcr.io/library/registry:2
cat > "$work/kind.yaml" <<YAML
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
containerdConfigPatches:
  - |-
    [plugins."io.containerd.grpc.v1.cri".registry.mirrors."localhost:5001"]
      endpoint = ["http://${registry}:5000"]
YAML
bash triton-backend/scripts/ci_kind_cluster.sh 1.37 "$cluster" --config "$work/kind.yaml" --kubeconfig "$work/kubeconfig" --wait 60s
docker network connect kind "$registry"
# Current containerd also uses per-host registry config.
for node in $(kind get nodes --name "$cluster"); do
  docker exec "$node" mkdir -p /etc/containerd/certs.d/localhost:5001
  printf '[host."http://%s:5000"]\n  capabilities = ["pull", "resolve"]\n' "$registry" |
    docker exec -i "$node" sh -c 'cat > /etc/containerd/certs.d/localhost:5001/hosts.toml'
done
docker build -f triton-backend/materializer/Dockerfile --build-arg "PYTHON_BASE_IMAGE=$PYTHON_BASE_IMAGE" \
  -t localhost:5001/triton-materializer:qualification .
docker push localhost:5001/triton-materializer:qualification
MATERIALIZER_TEST_IMAGE=$(docker image inspect localhost:5001/triton-materializer:qualification --format '{{index .RepoDigests 0}}')
export MATERIALIZER_TEST_IMAGE
export MATERIALIZER_TEST_KUBECONFIG="$work/kubeconfig"
MATERIALIZER_TEST_PLATFORM="linux/$(kubectl --kubeconfig "$work/kubeconfig" get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}')"
export MATERIALIZER_TEST_PLATFORM
cd triton-backend
python scripts/export_materialization_schema.py --check
export TRITON_VALIDATION_BACKEND_IMAGE="$MATERIALIZER_TEST_IMAGE"
python scripts/qualify_materializer.py --output "${MATERIALIZER_EVIDENCE_DIR:-$root/materializer-evidence}"
python -m unittest tests.test_materialization_kubernetes.MaterializerKubernetesTests.test_declared_startup_rollout_gates_replica_changes -v

# Run a complete direct S3 validation Job with the synthetic Triton runtime.
docker build --build-arg "HELPER=$MATERIALIZER_TEST_IMAGE" -t localhost:5001/validation-runtime:test tests/validation_runtime
docker push localhost:5001/validation-runtime:test
VALIDATION_TEST_RUNTIME=$(docker image inspect localhost:5001/validation-runtime:test --format '{{index .RepoDigests 0}}')
export VALIDATION_TEST_RUNTIME
export TRITON_VALIDATION_BACKEND_IMAGE="$VALIDATION_TEST_RUNTIME"
python -m unittest tests.test_candidate_validation_kubernetes -v


# The manual Triton qualification also uses this isolated cluster and its exact helper digest.
if [[ -n ${PERF_VALIDATION_TEST_TRITON:-} ]]; then
  : "${PERF_VALIDATION_TEST_VERSION:?Set the server version measured by the evaluator}"
  : "${DIRECT_S3_TEST_TRITON:?Set the direct-S3 runtime image digest}"
  sdk_image=$(python -c 'from app.services.candidate_validation.workload import perf_evaluator; print(perf_evaluator().image)')
  for node in $(kind get nodes --name "$cluster"); do
    for image in "$DIRECT_S3_TEST_TRITON" "$PERF_VALIDATION_TEST_TRITON" "$sdk_image"; do
      docker exec "$node" crictl pull "$image"
    done
  done

  qualification_s3="${cluster}-s3"
  export AWS_ACCESS_KEY_ID=candidate_test AWS_SECRET_ACCESS_KEY=candidate_test_password
  export TEST_KEY=model_reader HANDOFF_KEY=test_reader
  TEST_PASSWORD=$(openssl rand -hex 24)
  HANDOFF_PASSWORD=$(openssl rand -hex 24)
  export TEST_PASSWORD HANDOFF_PASSWORD VALIDATION_S3_CONFIG="$work/iam.json"
  bash scripts/ci_validation_readers.sh "$VALIDATION_S3_CONFIG"
  bash scripts/ci_s3_start.sh "$qualification_s3"
  docker network connect kind "$qualification_s3"
  storage_ip=$(docker inspect --format '{{(index .NetworkSettings.Networks "kind").IPAddress}}' "$qualification_s3")
  export DIRECT_S3_TEST_ENDPOINT="http://$storage_ip:9000"
  export CANDIDATE_IMPORT_TEST_S3_ENDPOINT=http://127.0.0.1:9000
  export DIRECT_S3_TEST_KUBECONFIG="$MATERIALIZER_TEST_KUBECONFIG"
  python -m unittest -v \
    tests.test_workspace_publication.WorkspacePublication.test_triton_serves_published_model_directly_from_s3 \
    tests.test_perf_validation_kubernetes
fi
