#!/usr/bin/env bash
# Keep the node digests shipped with each kind version, without relying on Docker Hub authentication.
set -euo pipefail

case "$1" in
  1.37) image=mirror.gcr.io/kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5 ;;
  1.32) image=mirror.gcr.io/kindest/node:v1.32.0@sha256:c48c62eac5da28cdadcf560d1d8616cfa6783b58f0d94cf63ad1bf49600cb027 ;;
  *) echo "Unsupported Kubernetes version: $1" >&2; exit 1 ;;
esac
cluster=${2:?Missing cluster name}
shift 2
kind create cluster --name "$cluster" --image "$image" "$@"

# Test pods also pull Docker Hub images. Keep the upstream registry as a fallback on cache misses.
nodes=$(kind get nodes --name "$cluster")
for node in $nodes; do
  docker exec "$node" mkdir -p /etc/containerd/certs.d/docker.io
  docker exec -i "$node" sh -c 'cat > /etc/containerd/certs.d/docker.io/hosts.toml' <<'TOML'
server = "https://registry-1.docker.io"
[host."https://mirror.gcr.io"]
  capabilities = ["pull", "resolve"]
TOML
done
