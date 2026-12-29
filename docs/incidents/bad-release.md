# Incident drill: a bad release returns errors

Issue: [#10](https://github.com/ryugA17/ticket-sales-devops/issues/10). Severity: SEV2. Local cluster, 28 December 2026 UTC. Since the fix below, `make drill NAME=bad-release` shows the automatic rollback.

## Summary

A new release failed nearly every order for 1 minute 46 seconds. A rollback ended it.

## Timeline

All times in UTC.

| Time | Event |
| --- | --- |
| 20:18:09 | The fault begins: a deploy with a wrong column name in the order query |
| 20:18:15 | The first order fails |
| 20:19:45 | The issue HighErrorRate opens |
| 20:19:56 | Acknowledged |
| 20:19:56 | `helm history tickets`, then `helm rollback tickets 301 --wait --wait-for-jobs` |
| 20:20:01 | The last order fails |
| 20:20:56 | The rollback is complete |
| 20:21:54 | No alert fires any more |
| 20:22:44 | The issue is closed |

Time to detect: 1 minute 36 seconds. Time to recover: 3 minutes 45 seconds. The targets are 5 and 15 minutes. Both count from the start of the fault. Detected means that the issue is open. Recovered means that no alert fires and no order is slow or fails.

A script did the repair with commands from the runbook only. It reacts at once, so the recovery time does not include a person who reads and thinks.

## Impact

17,665 of 51,563 requests failed with a 500 before any retry. After one retry, 17,661 buyers still had no order. No accepted order was lost: all 37,884 are stored and paid. The seat counts are correct. Orders fell from 182 to 16 per second.

## Cause

The release wrote to the column `buyer_id`, which does not exist. The health checks do not place an order, so the new pods became ready and replaced the good ones.

## What helped, what did not

- The rollback stopped the errors 5 seconds after it began. Helm needed 55 more seconds to finish.
- A client retry did not help, because every new pod had the same bug.
- The rollout did not stop the bad release. Only buyers noticed it.

## Follow-up

| Action | Issue | Done |
| --- | --- | --- |
| Place a test order after each deploy, and roll back if it fails | [#17](https://github.com/ryugA17/ticket-sales-devops/issues/17) | Yes |

## The drill again, with test orders

Each deploy now places 5 test orders. If one fails, Helm brings the last release back. Same fault and same load of 20 users.

| | Before, [#10](https://github.com/ryugA17/ticket-sales-devops/issues/10) | Rehearsal, fake GitHub | After, [#23](https://github.com/ryugA17/ticket-sales-devops/issues/23) |
| --- | --- | --- | --- |
| Who repaired it | The script, with the runbook | Helm | Helm |
| Until the test orders failed | There were none | 55 s | 54 s |
| Until the issue opened | 96 s | 106 s | 107 s |
| Time to recover | 225 s | 175 s | 177 s |
| Failed requests before retries | 17,665 of 51,563 | 8,697 of 42,375 | 8,358 of 45,386 |
| First to last failed request | 106 s | 53 s | 51 s |
| Buyers with no order after one retry | 17,661 | 8,696 | 8,352 |
| Accepted orders lost | 0 | 0 | 0 |

29 December 2026, one run each. About half as many requests fail. Two things did not get better:

- **Buyers still got errors for 51 seconds.** On a [new cluster](../results.md#test-orders-after-each-deploy-29-december-2026) it was 15 seconds, and why is unexplained. Helm places the test orders only when every pod is new, and by then buyers already use them. Testing one new pod before it gets buyers would avoid this. That is not built.
- **The issue does not open sooner.** The alert waits for a full minute of errors, as before.
