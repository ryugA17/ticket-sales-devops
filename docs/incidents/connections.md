# Incident drill: the database connections run out

Issue: [#11](https://github.com/ryugA17/ticket-sales-devops/issues/11). Severity: SEV2. Local cluster, 28 December 2026 UTC. Repeat it with `make drill NAME=connections`.

## Summary

A change for a big sale used up every database connection. Orders fell from 1,434 to 190 per second and some failed. A rollback ended it. The first issue did not name the cause. After a fix, the drill was run again and the first issue named it. In later rehearsals it was sometimes the second alert.

## Timeline

All times in UTC.

| Time | Event |
| --- | --- |
| 20:23:48 | The fault begins: a change to 6 API pods with 40 connections each |
| 20:24:02 | The first slow or failed order |
| 20:25:14 | The issue SeatCheckMissing opens |
| 20:25:25 | Acknowledged |
| 20:25:25 | `helm history tickets`, then `helm rollback tickets 303 --wait --wait-for-jobs` |
| 20:26:00 | The issue HighLatency opens, [#12](https://github.com/ryugA17/ticket-sales-devops/issues/12) |
| 20:26:11 | The rollback is complete |
| 20:27:23 | The last slow or failed order |
| 20:27:39 | No alert fires any more |
| 20:28:30 | Every issue is closed |

Time to detect: 1 minute 26 seconds. Time to recover: 3 minutes 51 seconds. The targets are 5 and 15 minutes. Both count from the start of the fault. Detected means that the issue is open. Recovered means that no alert fires and no order is slow or fails.

A script did the repair with commands from the runbook only. It reacts at once, so the recovery time does not include a person who reads and thinks.

## Impact

With 200 users, 186 of 174,422 requests failed before any retry: 95 had no answer within 10 seconds and 91 got a 503. 9,149 took longer than 500 ms. After one retry, 32 buyers still had no order. No accepted order was lost: all 204,704 are stored and paid. The seat counts are correct. Postgres refused connections with `too many clients already`.

## Cause

Postgres accepts 100 connections. The API pods alone could now use 246. A test checks this limit, but only for the values files. A change with `helm upgrade --set` skips it.

## What helped, what did not

- The rollback worked, and no accepted order was lost.
- The first alert was SeatCheckMissing. The monitor opened a new connection for each reading, so it was refused as well, and the graph of the connections was empty when it was needed. The script knew the cause. A person would have lost time here.
- 200 users sent about 1,430 orders per second, and the 3 workers finish about 850. Orders already piled up before the fault began. The OrderBacklog issue in the second run can come from this load and not only from the fault.
- The drill now lowers the load after the repair, so that the workers can catch up. The two runs in this report did not.
- In one later rehearsal with 100 users the connections ran out as well and the same alert fired, but 0 of 334,248 requests failed. The fault alone does not stop sales at that load.
- The last slow or failed order came 72 seconds after the rollback, and 76 seconds after it in the second run. The cause is not known.

## Follow-up

| Action | Issue | Done |
| --- | --- | --- |
| Keep the monitor's connection open, and alert at 90% of the connections | [#15](https://github.com/ryugA17/ticket-sales-devops/issues/15) | Yes |
| Refuse a release that can use more connections than Postgres has | [#16](https://github.com/ryugA17/ticket-sales-devops/issues/16) | No |

## The drill again, after the fix

| | Before | After |
| --- | --- | --- |
| First issue | SeatCheckMissing, [#11](https://github.com/ryugA17/ticket-sales-devops/issues/11) | DatabaseConnectionsHigh, [#18](https://github.com/ryugA17/ticket-sales-devops/issues/18) |
| Connections on the dashboard during the fault | No data | Shown |
| Time to detect | 86 s | 96 s |
| Time to recover | 231 s | 255 s |
| Failed requests before any retry | 186 of 174,422 | 190 of 164,214 |
| Buyers with no order after one retry | 32 | 9 |
| Accepted orders lost | 0 | 0 of 194,621 |
| Issues opened | 2 | 3, also OrderBacklog and HighLatency |

One run each. The fix makes the cause visible. The alert that names it is not always the first one. In 2 of 3 later rehearsals HighLatency came first and DatabaseConnectionsHigh second. The runbook of HighLatency starts with the database connections, so it still leads to the cause. In one of these runs Helm also gave up after 3 minutes. It does not make the outage shorter or smaller, and the differences in time are not a trend.
