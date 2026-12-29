# ApiDown

**SEV1.** No API pod is available. Nobody can buy a ticket.

## Check

1. `kubectl get pods -l app.kubernetes.io/component=api -o wide` and `kubectl describe` one of them.
2. Pods running but not ready usually means the database is down: check `kubectl get pod postgres-0`.
3. Pods pending means no node has room, or the app nodes are gone: `kubectl get nodes`.

## Mitigate

1. Database down: `kubectl describe pod postgres-0`, then see its logs. The API becomes ready again without a restart.
2. Scaled to zero by mistake: `kubectl scale deploy/api --replicas=2`.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
