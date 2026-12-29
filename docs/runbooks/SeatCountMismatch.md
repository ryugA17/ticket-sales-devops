# SeatCountMismatch

**SEV1.** At least one event has a seat count that differs from its orders, or more orders than seats. Buyers may be holding tickets that do not exist.

## Check

1. List the affected events: `kubectl exec deploy/monitor -- tickets check-seats`. `active` above `capacity` means oversold. Otherwise only the count is wrong.
2. Look for a cause: a recent deploy (`helm history tickets`), or a manual database change.

## Mitigate

1. If a release started within the last hour, roll it back first.
2. Stop all sales: `kubectl scale deploy/api --replicas=0`. Leave the workers running until no order is pending. A declined payment frees a seat, so changing the event earlier would let it sell again.
3. If `active` is above `capacity`, close the event: `UPDATE events SET capacity = <active>, reserved = <active> WHERE id = <id>;`. Decide with the business which buyers to contact.
4. If only the count is wrong, correct it: `UPDATE events e SET reserved = (SELECT count(*) FROM orders o WHERE o.event_id = e.id AND o.status IN ('pending', 'confirmed')) WHERE e.id = <id>;`.
5. Run the check from step 1 again, then start sales: `kubectl scale deploy/api --replicas=2`.

## Roll back

Find the last good revision with `helm history tickets`. Skip those with TEST in the description, and rollbacks to them. Then run `helm rollback tickets <revision> --wait --wait-for-jobs`. Database migrations stay in place.
