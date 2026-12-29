#!/usr/bin/env bash
# Set the smallest number of API pods, and wait until that many can take orders.
#
#   deploy/api-minimum.sh 6    before a planned sale
#   deploy/api-minimum.sh 2    after it
#
# The next `make up` also goes back to the number in the chart.
set -euo pipefail
cd "$(dirname "$0")/.."

PODS=${1:?how many pods}
k() { kubectl --context kind-tickets "$@"; }

MAXIMUM=$(k get hpa api -o jsonpath='{.spec.maxReplicas}')
if ! [[ $PODS =~ ^[1-9][0-9]*$ ]] || ((PODS > MAXIMUM)); then
  echo "The number of pods must be from 1 to $MAXIMUM, the most that Postgres has connections for." >&2
  exit 1
fi
helm --kube-context kind-tickets upgrade tickets deploy/chart --reuse-values \
  --set api.autoscaling.minReplicas="$PODS" --wait --wait-for-jobs --timeout 3m \
  --rollback-on-failure --no-hooks >/dev/null # the same code, so no test orders
for _ in $(seq 90); do
  READY=$(k get deploy api -o jsonpath='{.status.readyReplicas}')
  if ((${READY:-0} >= PODS)); then
    echo "$READY API pods are ready, the minimum is $PODS"
    exit 0
  fi
  sleep 1
done
echo "Only ${READY:-0} of $PODS API pods are ready after 90 seconds" >&2
exit 1
