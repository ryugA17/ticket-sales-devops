# SeatCheckMissing

**SEV2.** The seat check gives no result. Sales go on, but overselling would not be noticed.

## Check

1. `kubectl get pods -l app.kubernetes.io/component=monitor` and `kubectl logs deploy/monitor`.
2. A failed query is logged as `/metrics failed`. The usual causes are a lost database or a query slower than 5 seconds.

## Mitigate

1. Check by hand now: `kubectl exec deploy/api -- tickets check-seats`.
2. Restart the monitor: `kubectl rollout restart deploy/monitor`.
3. If the query is too slow, see `tickets_seat_check_duration_seconds` on the dashboard's data source.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
