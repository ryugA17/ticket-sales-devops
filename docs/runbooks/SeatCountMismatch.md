# SeatCountMismatch

**SEV1.** At least one event has a seat count that differs from its orders, or more orders than seats. Buyers may be holding tickets that do not exist.

## Check

1. List the affected events: `kubectl exec deploy/api -- tickets check-seats`. `active` above `capacity` means oversold. Otherwise only the count is wrong.
2. Look for a cause: a recent deploy (`helm history tickets`), or a manual database change.

## Mitigate

1. If a release started within the last hour, roll it back first.
2. If `active` is above `capacity`, stop sales of that event by setting `capacity` to `reserved`, then decide with the business which buyers to contact.
3. If only the count is wrong, correct it in one statement: `UPDATE events e SET reserved = (SELECT count(*) FROM orders o WHERE o.event_id = e.id AND o.status IN ('pending', 'confirmed')) WHERE e.id = <id>;`. Scale the API and workers to zero first, so no order changes in between.

## Roll back

Find the last good revision with `helm history tickets`, then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
