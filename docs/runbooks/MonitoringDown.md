# MonitoringDown

**SEV2.** The check outside the cluster got no fresh heartbeat for 3 minutes. No alert can be trusted until this is fixed. Buyers may not notice anything.

The heartbeat is the alert `AlwaysFiring`. It goes from Prometheus to Alertmanager to the incident bot, and the check on the laptop reads it there. Any of the three may have stopped, or the whole cluster.

## Check

1. Find what is not running: `kubectl get pods -n monitoring` and `kubectl get pods -l app.kubernetes.io/component=incident-bot`. If this gives no answer, the cluster itself is down.
2. If every pod runs, look for errors: `kubectl logs -n monitoring prometheus-monitoring-kube-prometheus-prometheus-0 --tail=50`, the same for `alertmanager-monitoring-kube-prometheus-alertmanager-0`, and `kubectl logs deploy/incident-bot`.
3. Check that buyers can still order: `curl http://127.0.0.1:8080/readyz`.

## Mitigate

1. Delete the pod that has stopped working. Kubernetes starts it again.
2. If the `infra` node is down, start it with `docker start tickets-worker`.
3. If the cluster was stopped on purpose, run `make pause` now, and `make resume` later. `make down` ends the check by itself.

## Roll back

Find the last good revision with `helm history monitoring -n monitoring`, then run `helm rollback monitoring <revision> -n monitoring --wait`.
