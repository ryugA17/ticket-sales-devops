# Incident drill: a node is lost during a sale

Issue: [#14](https://github.com/ryugA17/ticket-sales-devops/issues/14). Severity: SEV3. Local cluster, 28 December 2026 UTC. Repeat it with `make drill NAME=node-lost`.

## Summary

One of the two app nodes was stopped cleanly, with one of the two API pods. Buyers noticed nothing. A new API pod was ready on the other node after 81 seconds.

## Timeline

All times in UTC.

| Time | Event |
| --- | --- |
| 20:34:13 | The fault begins: `docker stop tickets-worker2` |
| 20:35:34 | A new API pod is ready on `tickets-worker3` |
| 20:36:30 | The issue NodeNotReady opens |
| 20:36:41 | Acknowledged |
| 20:36:41 | `docker start tickets-worker2`, then wait until the node is ready |
| 20:36:43 | `kubectl rollout restart deploy/api deploy/worker` |
| 20:37:09 | No alert fires any more |
| 20:38:00 | The issue is closed |

Time to detect: 2 minutes 17 seconds. Time to recover: 2 minutes 56 seconds. The targets are 5 and 15 minutes. Both count from the start of the fault. Detected means that the issue is open. Recovered means that no alert fires and no order is slow or fails.

A script did the repair with commands from the runbook only. It reacts at once, so the recovery time does not include a person who reads and thinks.

## Impact

0 of 43,631 requests failed and none took longer than 500 ms. All 47,599 accepted orders are stored and paid. The seat counts are correct. For 81 seconds only one API pod was running.

## Cause

The node was stopped on purpose. `docker stop` lets the processes on the node end first. A power cut gives them no time, so it can break some requests. This drill does not show that.

## What helped, what did not

- The API and the workers run on both nodes, so one was enough at this load.
- After the first rehearsal every pod stayed on one node, although the other was back. The next lost node would have stopped the API. The runbook now has a step that spreads the pods, and this drill used it.
- The node with Postgres and the monitoring was not part of this drill. If it is lost, sales stop.

## Follow-up

| Action | Issue | Done |
| --- | --- | --- |
| Spread the pods after a node returns, in the runbook |  | Yes |
