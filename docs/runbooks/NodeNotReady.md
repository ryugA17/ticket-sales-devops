# NodeNotReady

**SEV3.** A node stopped answering. After 30 seconds, its pods start again on another node.

## Check

1. `kubectl get nodes` and `kubectl get pods -o wide`.
2. On kind, check that the node's container runs: `docker ps -a`.

## Mitigate

1. Start the node again: `docker start <node>`.
2. Wait for it: `kubectl wait --for=condition=Ready nodes --all --timeout=180s`.
3. Pods do not move back by themselves, so the next lost node could take all of them. Spread them again: `kubectl rollout restart deploy/api deploy/worker`.
4. If it is the `infra` node, Postgres and monitoring are down with it. Its data cannot move to another node, so bring this node back first.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
