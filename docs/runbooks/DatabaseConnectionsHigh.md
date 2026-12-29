# DatabaseConnectionsHigh

**SEV2.** More than 90% of the Postgres connections are in use. At 100% new pods cannot connect, and buyers wait or get a 503.

## Check

1. `helm history tickets`. The usual cause is a change that raised the number of pods or the size of their pools.
2. `helm get values tickets --all` shows both. The API can use `api.autoscaling.maxReplicas` x (`api.poolSize` + 1) connections and the workers `worker.replicas` x `worker.poolSize`. Together they may use at most 45, because a rollout can double them.
3. `kubectl logs postgres-0 --tail=20` shows `too many clients already` when the limit is reached. `psql` is then refused as well.

## Mitigate

1. After a change, roll back as described below. This is the fastest way.
2. Without a change, lower `api.poolSize` or `worker.poolSize`. Do not add pods. Each one takes more connections.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
