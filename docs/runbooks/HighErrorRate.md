# HighErrorRate

**SEV2.** More than 2% of buyer requests fail with a server error.

## Check

1. Open the dashboard's *Warnings and errors* panel, or `kubectl logs -l app.kubernetes.io/component=api --prefix --tail=50`.
2. 503 means the database is unreachable or every connection is busy. 500 means a bug or a schema problem.
3. Compare the start time with `helm history tickets`.

## Mitigate

1. If it started with a deploy, see the newest line of `helm history tickets`. *Rollback* means that the test orders failed and Helm already brought the last release back. The alert ends a few minutes later. If there is no rollback, do it yourself.
2. If replies are 503, check `postgres-0` and the *Database connections* panel.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
