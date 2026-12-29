# PodCrashLooping

**SEV3.** A pod keeps crashing. Healthy pods keep serving, so buyers may not notice.

## Check

1. `kubectl logs <pod> --previous` shows the last crash.
2. `kubectl describe pod <pod>`: `OOMKilled` means the memory limit was reached.

## Mitigate

1. If it started with a deploy, roll back.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
