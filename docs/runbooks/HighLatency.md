# HighLatency

**SEV2.** p95 for `POST /orders` is above 500 ms.

## Check

1. *Database connections* near the limit means requests wait for a connection.
2. Look for lock waits, and for who causes them: `kubectl exec postgres-0 -- psql -U tickets -c "SELECT pid, pg_blocking_pids(pid) AS blocked_by, now() - query_start AS waiting, left(query, 60) AS query FROM pg_stat_activity WHERE wait_event_type = 'Lock'"`. Many waits on `UPDATE events` mean one hot event.

## Mitigate

1. Find a pid that is in `blocked_by` but never in `pid`. That session holds the lock. If it stays the same for several seconds, end only that one: `SELECT pg_terminate_backend(<pid>);`. The sessions in `pid` are waiting buyers, so leave them alone.
2. If load is high and locks are not the cause, add API pods: `kubectl scale deploy/api --replicas=3`. Check the connection limit first.

## Roll back

Find the last good revision with `helm history tickets`, then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
