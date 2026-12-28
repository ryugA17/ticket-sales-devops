# Incident drill: the workers stop and orders pile up

Issue: [#13](https://github.com/ryugA17/ticket-sales-devops/issues/13). Severity: SEV2. Local cluster, 28 December 2026 UTC. Repeat it with `make drill NAME=worker-stop`.

## Summary

No order was paid for about 1 minute 50 seconds. Buyers could still order, and no order was lost. After the workers started again, the backlog was gone in about 1 minute. In a second run that took almost 2 minutes.

## Timeline

All times in UTC.

| Time | Event |
| --- | --- |
| 20:29:49 | The fault begins: the workers are scaled to zero |
| 20:31:35 | The issue OrderBacklog opens |
| 20:31:38 | Acknowledged |
| 20:31:38 | `kubectl scale deploy/worker --replicas=3` |
| 20:32:08 | No alert fires any more |
| 20:33:02 | The issue is closed |

Time to detect: 1 minute 46 seconds. Time to recover: 2 minutes 19 seconds. The targets are 5 and 15 minutes. Both count from the start of the fault. Detected means that the issue is open. Recovered means that no alert fires and no order is slow or fails.

A script did the repair with commands from the runbook only. It reacts at once, so the recovery time does not include a person who reads and thinks.

## Impact

0 of 37,983 requests failed. The oldest order waited 108 seconds for its payment, and the target is 30 seconds. All 41,976 accepted orders are stored and paid. The seat counts are correct.

## Cause

Someone scaled the workers to zero by hand. The orders wait in the database, so they were paid as soon as the workers were back.

## What helped, what did not

- The queue in the database kept every order.
- One issue opened, because MonitoringDataMissing was held back.
- The plan was to add workers for the backlog. That was not needed: 3 workers cleared about 20,000 orders while 182 new ones came in per second. A backlog during a sale with 660 orders per second would take longer. This drill does not show how long.

## The second run

The script changed after a review, so the drill ran again, [#22](https://github.com/ryugA17/ticket-sales-devops/issues/22).

| | First run | Second run |
| --- | --- | --- |
| Time to detect | 106 s | 119 s |
| Time to recover | 139 s | 226 s |
| Most orders waiting | About 19,600 | About 22,200 |
| From the repair until the backlog was gone | About 1 minute | Almost 2 minutes |
| Failed requests | 0 of 37,983 | 0 of 53,713 |
| Accepted orders lost | 0 of 41,976 | 0 of 57,682 |

The workers cleared the second backlog more slowly. The cause is not known.

## Follow-up

| Action | Issue | Done |
| --- | --- | --- |
| Find out why the same backlog can take twice as long to clear | None yet | No |
