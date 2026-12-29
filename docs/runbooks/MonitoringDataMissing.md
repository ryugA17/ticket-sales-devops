# MonitoringDataMissing

**SEV2.** Prometheus gets no data from the source named in the alert. Alerts that need this source cannot fire. It also fires when every worker or every API pod is stopped. If ApiDown or OrderBacklog is active too, start with that one.

## Check

1. `make dashboard` does not show this source. Use `kubectl port-forward -n monitoring service/prometheus-operated 9090` and open *Status, Target health*.
2. `kube-state-metrics` runs in the `monitoring` namespace. `api` and `worker` run in `default`.

## Mitigate

1. Restart the source, for example `kubectl rollout restart -n monitoring deploy/monitoring-kube-state-metrics`.
2. Until it returns, check pods and nodes by hand with `kubectl get pods,nodes`.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
