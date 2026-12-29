#!/usr/bin/env bash
# Create the local cluster if needed, then build and install the current code. Safe to rerun.
set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER=tickets
export HELM_KUBECONTEXT=kind-$CLUSTER
k() { kubectl --context "kind-$CLUSTER" "$@"; }

if [[ $(helm version --short) != v4.* ]]; then
  echo "This needs Helm 4, for --rollback-on-failure." >&2
  exit 1
fi

if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  kind create cluster --config deploy/kind.yaml --wait 180s
fi
k wait --for=condition=Ready nodes --all --timeout=180s
k apply -k deploy/metrics-server >/dev/null

# Passwords go through stdin, because other users can read command arguments.
random_password() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
k get secret tickets-db >/dev/null 2>&1 ||
  k create secret generic tickets-db --from-file=password=/dev/stdin < <(random_password)

# Helm was killed halfway, which locks the release.
if [[ $(helm status tickets 2>/dev/null) =~ STATUS:\ pending-(upgrade|rollback) ]]; then
  (cd app && uv run python checks/faults.py unlock)
fi
if helm get values tickets 2>/dev/null | grep -q 'repository: check/'; then
  echo "A check was stopped before it could clean up. Its faults must not become real issues."
  k delete secret/github-token configmap/incident-bot-ready --ignore-not-found
fi

STACK=kube-prometheus-stack-96.11.0
STACK_SHA256=ac896d7acdda6d1e90abef05eb2006720c225deeb0eff77ac204b1ae65b61e03
STACK_FILE=deploy/monitoring/.cache/$STACK.tgz
if ! echo "$STACK_SHA256  $STACK_FILE" | sha256sum --check --status 2>/dev/null; then
  mkdir -p deploy/monitoring/.cache
  curl -fsSL --retry 5 --retry-all-errors --connect-timeout 10 -o "$STACK_FILE" \
    "https://github.com/prometheus-community/helm-charts/releases/download/$STACK/$STACK.tgz"
  echo "$STACK_SHA256  $STACK_FILE" | sha256sum --check --quiet
fi
k get namespace monitoring >/dev/null 2>&1 || k create namespace monitoring
k get secret -n monitoring grafana-admin >/dev/null 2>&1 ||
  k create secret generic -n monitoring grafana-admin \
    --from-literal=admin-user=admin --from-file=admin-password=/dev/stdin < <(random_password)
helm upgrade --install monitoring "./$STACK_FILE" -n monitoring -f deploy/monitoring/values.yaml \
  --wait --timeout 8m >/dev/null
k apply -k deploy/monitoring/logs >/dev/null

docker compose build --quiet api
# A tag taken from the image content means every code change starts a rollout.
# The prefix keeps it text. Helm reads a hash with only digits as a number and changes it.
TAG=build-$(docker image inspect tickets:local --format '{{.Id}}' | cut -d: -f2 | cut -c1-12)
docker tag tickets:local "tickets:$TAG"
kind load docker-image "tickets:$TAG" --name "$CLUSTER" >/dev/null

# Without autoscaling, Helm owns the API's replica count. When Helm gives it up, Kubernetes
# would fall back to 1 pod in the middle of the upgrade, so another owner keeps the number.
if k get deploy api >/dev/null 2>&1 && ! k get hpa api >/dev/null 2>&1; then
  k apply --server-side --force-conflicts --field-manager=keep-replicas -f - >/dev/null <<EOF
apiVersion: apps/v1
kind: Deployment
metadata: {name: api, namespace: default}
spec: {replicas: $(k get deploy api -o jsonpath='{.spec.replicas}')}
EOF
fi
# Helm places test orders at the end. If they fail, the last release comes back, unless there is
# none or it is one of a drill or a check.
ROLLBACK=()
if helm status tickets >/dev/null 2>&1; then
  CAN_GO_BACK=$(cd app && uv run python checks/faults.py can-go-back)
  if [[ $CAN_GO_BACK == yes ]]; then
    ROLLBACK=(--rollback-on-failure)
  else
    echo "The last release is one of a drill or a check, so a failed deploy is not rolled back."
  fi
fi
if ! helm upgrade --install tickets deploy/chart -f deploy/chart/values-local.yaml \
  --set image.tag="$TAG" --wait --wait-for-jobs --timeout 5m "${ROLLBACK[@]}" "$@" >/dev/null; then
  echo "The deploy failed. If the test orders ran, they say:" >&2
  k logs job/test-orders >&2 || true
  helm history tickets --max 3 >&2
  ((${#ROLLBACK[@]})) || echo "Nothing was rolled back. Fix the code, or run make fault-clear." >&2
  exit 1
fi
# Alerts during the first install are normal. The bot gets its token after it forgot them. The
# marker is needed because the first run may stop halfway.
if ! k get configmap incident-bot-ready >/dev/null 2>&1; then
  k rollout status -n monitoring --timeout=300s \
    statefulset/prometheus-monitoring-kube-prometheus-prometheus
  (cd app && uv run python checks/fake_bot.py)
  k create configmap incident-bot-ready
fi
./deploy/github-token.sh cluster
k rollout status -n kube-system deployment/metrics-server --timeout=120s
k rollout status -n monitoring statefulset/loki --timeout=180s
k rollout status -n monitoring deployment/alloy --timeout=180s
k get pods -o wide
echo "API: http://127.0.0.1:8080"
