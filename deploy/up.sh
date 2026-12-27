#!/usr/bin/env bash
# Create the local cluster if needed, then build and install the current code. Safe to rerun.
set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER=tickets
export HELM_KUBECONTEXT=kind-$CLUSTER
k() { kubectl --context "kind-$CLUSTER" "$@"; }

if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  kind create cluster --config deploy/kind.yaml --wait 180s
fi
k wait --for=condition=Ready nodes --all --timeout=180s
k apply -k deploy/metrics-server >/dev/null

if ! k get secret tickets-db >/dev/null 2>&1; then
  head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' |
    k create secret generic tickets-db --from-file=password=/dev/stdin
fi

docker compose build --quiet api
# A tag taken from the image content means every code change starts a rollout.
TAG=$(docker image inspect tickets:local --format '{{.Id}}' | cut -d: -f2 | cut -c1-12)
docker tag tickets:local "tickets:$TAG"
kind load docker-image "tickets:$TAG" --name "$CLUSTER" >/dev/null

helm upgrade --install tickets deploy/chart -f deploy/chart/values-local.yaml \
  --set image.tag="$TAG" --wait --wait-for-jobs --timeout 5m "$@" >/dev/null
k rollout status -n kube-system deployment/metrics-server --timeout=120s
k get pods -o wide
echo "API: http://127.0.0.1:8080"
