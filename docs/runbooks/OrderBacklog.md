# OrderBacklog

**SEV2.** An order has waited more than 30 seconds for its payment. Seats stay reserved, so nothing is oversold.

## Check

1. `kubectl get pods -l app.kubernetes.io/component=worker` and their logs.
2. Compare *accepted* and *finished* on the dashboard. Workers may be stopped, crashing or too few.

## Mitigate

1. No workers: `kubectl scale deploy/worker --replicas=2`.
2. Too few: add replicas. One replica finishes about 276 orders per second. Each uses up to 4 database connections.

## Roll back

Find the last good revision with `helm history tickets`, then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
