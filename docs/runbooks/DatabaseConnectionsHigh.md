# DatabaseConnectionsHigh

**SEV2.** More than 90% of the Postgres connections are in use. At 100% new pods cannot connect, and buyers wait or get a 503.

## Check

1. `helm history tickets`. The usual cause is a change that raised the number of pods or the size of their pools.
2. `helm get values tickets --all` shows both. Compare them with the safe limit below.
3. `kubectl logs postgres-0 --tail=20` shows `too many clients already` when the limit is reached. `psql` is then refused as well.

## Mitigate

1. After a change, roll back as described below. This is the fastest way.
2. Without a change, lower `api.poolSize` or `worker.poolSize`. Do not add pods. Each one takes more connections.

## The safe limit

The API and the workers together may use at most **45** connections. Check this before you change a number of pods or a pool size:

```
api.autoscaling.maxReplicas x (api.poolSize + 1) + worker.replicas x worker.poolSize <= 45
```

The current values use all 45, which is 6 x (5 + 1) + 3 x 3. To add pods, make the pools smaller.

| Postgres accepts | 100 |
| --- | --- |
| Twice the 45, because in a rollout the old and the new pods can run at the same time | 90 |
| Two monitor pods in a rollout | 2 |
| The migration, or later the test orders | 1 |
| Kept by Postgres for superusers | 3 |
| Left for people | 3 |
| **Together** | **99** |

`test_connection_limit.py` checks the values files. **Nothing checks a change with `helm upgrade --set`.** The chart accepts it, as the connection drill showed. That is open in [#16](https://github.com/ryugA17/ticket-sales-devops/issues/16).

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
