# OrderBacklog

**SEV2.** An order has waited more than 30 seconds for its payment. Seats stay reserved, so nothing is oversold.

## Check

1. `kubectl get pods -l app.kubernetes.io/component=worker` and their logs.
2. Compare *accepted* and *finished* on the dashboard. Workers may be stopped, crashing or too few.

## Mitigate

1. No workers: `kubectl scale deploy/worker --replicas=3`.
2. Too few: raise `worker.replicas` in the chart. The Postgres connection limit is already used up, so lower the pools at the same time, for example `worker.replicas=4` with `worker.poolSize=2`. That pair fits the limit, but was not load tested. `test_connection_limit.py` checks any other choice.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
