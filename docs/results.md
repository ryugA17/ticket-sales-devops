# Results

**Failed requests** are counted before any retry. **Lost orders** are orders that a buyer could not place even after one retry, or that were accepted and then not stored.

## PR1 baseline, 27 December 2026

**Median p95 for `POST /orders` with 20 users is 20.5 ms.** The three runs gave 20.5, 21.5 and 20.0 ms. The limit is 500 ms. This replaces 24.3 ms, measured before the code review fixes. The two versions were not measured side by side, so this is not a claimed speedup.

- Run it with `make baseline`. Each run lasts 15 seconds after a 3 second warm-up and has about 2,690 samples.
- **User wait time:** each user waits a random 50 to 150 ms, 100 ms on average, after each reply before ordering again. All users buy from one event with a million tickets.
- **Offered load:** about 179 orders per second. That is what 20 users with this wait time send. It is not the maximum capacity, which PR1 did not measure. Failed requests: 0. Lost orders: 0. These runs never retry.
- Machine: 24 cores, 15 GB of RAM, Docker 29.10.2, Compose stack with one API process, one worker and Postgres 18.
- Code: the commit that adds this file.

**What the profile shows.** In a separate run before the review fixes, the API process used 56 to 66% of one core, Postgres about 24% and the load script about 45%. None of them was at its limit, so this does not show which one would limit a higher load. PR4 raises the load until a target is missed and finds the limit then.

**Known gap.** One worker finishes about 18 orders per second, because each fake payment takes 50 ms and it handles one order at a time. At 178 orders per second a backlog grows, and orders miss the 30 second target. No seat count was wrong. PR2 lets a worker take several payments at once. PR4 covers scaling.

## PR2 on local Kubernetes, 27 December 2026

Same machine, users and wait time as PR1. The cluster is kind with one control plane and three workers, running on the same machine as the load script. Measured after the code review fixes.

**Latency.** The limit for one replica is 35.5 ms, which is the PR1 median plus 15 ms. Failed requests: 0. Lost orders: 0.

| Setup | Median p95 | Three runs | Offered load |
| --- | --- | --- | --- |
| PR1 on Compose | 20.5 ms | 20.5, 21.5, 20.0 | 179/s |
| PR2 on kind, one API replica | 25.3 ms | 25.3, 27.9, 25.3 | 177/s |
| PR2 on kind, two API replicas (normal) | 21.1 ms | 19.0, 21.7, 21.1 | 180/s |

Before the review fixes, kind gave 23.0 ms with one replica and 16.4 ms with two. The versions were not measured side by side, so the cause of the difference is not known.

**Worker speed.** One replica with a 50 ms payment, a full backlog and no API traffic. One 10 second sample per setting. Run it with `make worker-rate`.

| Payments at once | Orders finished per second |
| --- | --- |
| 1 | 18 |
| 8 | 138 |
| 16 | 276 |

The payment time sets the rate: 16 slots at 50 ms cannot pass 320 per second. The chart uses 2 replicas with 16 slots, about 550 per second if both scale alike, which was not measured. One replica alone still finishes more than the 179 per second that arrive. In the latency runs, at most 50 orders were pending and none for more than 0.25 seconds.

**Database connections.** The most seen was 28. The worst case during a deploy is 48: 3 API pods with 10 and one more for the readiness check, 3 worker pods with 4, and 3 for migration and waiting pods. Postgres allows 100 and keeps 3 of them for administrators.

**Changes under load.** 20 users kept buying during each change. Run it with `make live-cluster`.

| Change | Orders sent | Failed requests | Lost orders | Oldest pending order |
| --- | --- | --- | --- | --- |
| Delete one API pod | 2,310 | 0 | 0 | 0.24 s |
| Deploy API and workers | 1,769 | 0 | 0 | 0.23 s |
| Deploy with a migration, then `helm rollback` | 4,016 | 0 | 0 | 0.26 s |

A release whose worker crashes on startup makes Helm fail, and both healthy workers keep running.

**Connections dropped during rollback.** Five rollbacks under load with client retries off. 20 users reused their connection and 10 opened a new one for each order. Run it with `make rollbacks`.

| Version | Requests | Failed requests | On reused connections | On new connections |
| --- | --- | --- | --- | --- |
| Before the fix | 18,517 | 6 | 6 | 0 |
| After the fix | 18,212 | 0 | 0 | 0 |

- **Cause.** Kubernetes stopped sending new connections to a leaving pod about 5 seconds before the pod shut down, so the order of events was right. Connections that were already open stayed on the old pod. The pod closed them at shutdown, 5.06 seconds later, sometimes just as a user sent an order. None of the 6 failed requests had created an order.
- **Fix.** For 8 seconds after the stop signal, a leaving pod still accepts requests and closes each connection with its next reply. Clients then open a connection to another pod.
- **Limit.** A client that sends nothing during those 8 seconds and then sends at the exact moment of closing can still see one failure.

## PR3 monitoring and alerts, 27 December 2026

Same machine, users and wait time. Prometheus, Alertmanager, Grafana, Loki and Alloy run on the `infra` node.

![Dashboard during a run with 20 users, a few minutes after the alert tests](images/dashboard.png)

**Time from fault to alert.** Each fault was real and was repaired afterwards. Every alert also reached Alertmanager. The times are checked every second. Run it with `make alerts`.

The two time columns come from **one run** on the reviewed code. Earlier runs of the same fault are listed apart, because the code review changed four of the rules after them.

| Alert | Level | Fault | Fired after | Cleared after the repair | Earlier runs, fired after | Runs in total |
| --- | --- | --- | --- | --- | --- | --- |
| SeatCountMismatch | SEV1 | Add 1 to one seat count by hand | 13 s | 13 s | 19 s, 20 s | 3 |
| ApiDown | SEV1 | Stop every API pod | 51 s | 14 s | 50 s | 2 |
| SeatCheckMissing | SEV2 | Stop the monitor | 97 s | 29 s | 83 s | 2 |
| SeatCheckMissing | SEV2 | Monitor runs, but its query fails | 82 s | 28 s | 70 s | 2 |
| MonitoringDataMissing | SEV2 | Stop kube-state-metrics | 97 s | 14 s | 83 s | 2 |
| HighErrorRate | SEV2 | Rename the orders table | 97 s | 119 s | 97 s | 2 |
| HighLatency | SEV2 | Hold the lock of a hot event | 87 s | 88 s | 94 s, 94 s | 3 |
| OrderBacklog | SEV2 | Stop every payment worker | 111 s | 28 s | 110 s | 2 |
| PodCrashLooping | SEV3 | Start a pod that always crashes | 51 s | 14 s | never, then 50 s | 3 |
| NodeNotReady | SEV3 | Stop an app node | 118 s | 27 s | 124 s, 125 s | 3 |

Two or three runs show the rough size of each delay, not its spread. PodCrashLooping never fired in its first run. That rule was replaced. MonitoringDataMissing also fired while every API pod and worker was stopped, as it should.

**Five rollbacks under load, client retries off.** 36,879 orders sent, 0 failed requests, 0 lost orders.

**Monitoring pods.** After the alert faults and the rollbacks, none of the 11 monitoring containers had restarted, and the kernel had killed nothing in them for using too much memory.

**Quiet when healthy.** Run it with `make quiet`.

- 60 seconds with 20 users: 12,203 orders sent, 0 failed requests, 0 lost orders.
- A deploy and a rollback under load: 15,992 orders sent, 0 failed requests, 0 lost orders.
- No alert fired or was pending in the whole 247 seconds.
- During the 60 seconds, the one-query seat check ran 791 times with 0 false mismatches. The same numbers read in two queries gave 99 false mismatches in 791 checks.

These numbers are from the reviewed code. An earlier run had the same outcome.

**Latency.** The limits are the PR2 medians plus 10 ms. Failed requests: 0. Lost orders: 0.

| Setup | PR2 median p95 | PR3 median p95 | Three runs | Limit |
| --- | --- | --- | --- | --- |
| One API replica | 25.3 ms | 24.9 ms | 24.1, 25.8, 24.9 | 35.3 ms |
| Two API replicas (normal) | 21.1 ms | 17.8 ms | 18.2, 17.8, 17.6 | 31.1 ms |

PR3 is not faster. The two versions were not measured side by side, so the difference is not a claimed speedup.

**Memory** of all four kind nodes together.

| | Total |
| --- | --- |
| Before monitoring, idle | 1,891 MiB |
| With monitoring, idle | 3,602 MiB |
| With monitoring, just after two minutes of load | 4,094 MiB |

The monitoring pods use 1,064 MiB of the last figure. Grafana is the largest with 474 MiB, two helper containers included. The machine still had 6.2 GB available for Locust in PR4. Every monitoring container has a memory limit. Metrics are kept for 2 days or 1 GB, and logs for 48 hours.

**Known limits.** If Prometheus itself or the whole `infra` node stops, nothing reports it, because every alert depends on them. Alerts have no receiver until PR5.

## PR4 load tests and autoscaling, 28 December 2026

Everything runs on one laptop: Intel i7-13700HX, 24 threads, 15 GB of memory. The cluster, the monitoring and Locust share it.

**How it is measured.** A Locust user opens an event, buys a ticket and looks at the order, with a random 1 to 3 seconds between actions. No request is retried. A step passes when p95 for `POST /orders` is below 500 ms, at most 0.5% of requests fail, and no order stays pending for 30 seconds. Users are raised in steps of 1,000, so the true limit lies between the last pass and the first miss. Each step at the limit was held for 5 minutes. The first table is from one run each, and the highest passing loads were then repeated three times. Run it with `make capacity`.

**Highest load that passed**

| Test | Before: 2 fixed API pods, 2 workers | After: 2 to 6 API pods, 3 workers |
| --- | --- | --- |
| 100 events | 2,000 users, 331 orders/s | 5,000 users, 785 orders/s |
| One hot event | 2,000 users, 330 orders/s | 3,000 users, 496 orders/s |

**Every 5-minute step.** p95 is measured by Locust. "Lock waits" is the average number of database sessions that wait for another order's transaction.

| Test | Users | Result | p50 | p95 | p99 | Orders/s | Cores per API pod | Postgres cores | Lock waits | Failed requests | Lost orders | 409 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Before, 100 events | 2,000 | pass | 14 | 59 ms | 85 | 331 | 0.91 to 0.95 | 0.56 | 0 | 0 of 298,507 | 0 | 0 |
| Before, 100 events | 3,000 | missed | 98 | 630 ms | 780 | 461 | 1.03 to 1.08 | 0.66 | 0 | 0 of 416,254 | 0 | 0 |
| Before, hot event | 2,000 | pass | 15 | 66 ms | 95 | 330 | 0.84 to 0.94 | 0.61 | 1.0 | 0 of 298,292 | 0 | 0 |
| Before, hot event | 3,000 | missed | 330 | 1,000 ms | 1,200 | 420 | 0.96 to 1.10 | 1.12 | 6.4 | 0 of 379,361 | 0 | 0 |
| After, 100 events | 4,000 | pass | 9 | 43 ms | 68 | 663 | 0.77 to 0.83 | 1.35 | 0 | 0 of 598,937 | 0 | 0 |
| After, 100 events | 5,000 | pass | 120 | 370 ms | 520 | 785 | 1.07 to 1.12 | 1.92 | 0 | 0 of 709,525 | 0 | 0 |
| After, hot event | 3,000 | pass | 13 | 73 ms | 110 | 496 | 0.60 to 0.70 | 1.47 | 4.4 | 0 of 448,075 | 0 | 0 |
| After, hot event | 4,000 | missed | 1,700 | 3,600 ms | 4,900 | 369 | 0.42 to 0.51 | 3.03 | 17.1 | 0 of 333,002 | 0 | 0 |

With 6,000 users and 100 events, a one-minute step missed the target with p95 1,300 ms. It ran before the scaling threshold was lowered, with the same 6 pods.

**The highest passing loads, three times each** on the reviewed code, 5 minutes per run. No request failed, no order was lost, nothing sold out and no alert fired in any of the six runs.

| Test | Users | p95 of each run | Median p95 | Median orders/s |
| --- | --- | --- | --- | --- |
| 100 events | 5,000 | 370, 480, 380 ms | 380 ms | 783 |
| One hot event | 3,000 | 63, 67, 65 ms | 65 ms | 497 |

5,000 users is close to the limit of 500 ms, and later runs of the same code on a busier laptop missed it. See the next section. An earlier 5-minute run that started with 2 pods, and with the slower first scaling threshold, missed it with p95 1,400 ms. These runs started after one minute at a lower load.

**What limits it**

- **Before: the API pods.** One pod is one Python process, which uses about one core and no more, although its limit is 2. Both pods sat at 1.0 to 1.1 cores while Postgres used 0.7 of its 4. Adding pods moved the limit, which confirms it.
- **After, 100 events: still the API pods**, now six of them at 1.1 cores. More pods need more database connections. The limit of 100 is used up by the worst case.
- **After, one hot event: the event's row.** The API pods are half idle, while 17 sessions queue for the same row. More load makes it worse: 369 orders/s at 4,000 users, against 496 at 3,000. This is not fixed in PR4. The next section fixes it.
- **Not Locust.** Its busiest process used 25% of one core. **Not the laptop.** CPU was at most 62% busy, and at least 4.7 GB of memory was available. The test stops below 2 GB.

**Workers use a fixed count.** They mostly wait for payments, so their CPU does not show a backlog. One 10-second sample each: 1 worker finishes 276 orders/s, 2 finish 563, 3 finish 853. Six API pods accept 785, so the count is 3. Two workers fell behind at 650 orders/s in an earlier run, with up to 3,528 orders pending.

**A sudden jump** from 0 to 4,000 users in 20 seconds, with `make autoscale`. Pods went from 2 to 6 in 47 seconds, and back to 2 about two minutes after the load ended. While pods were missing, buyers waited: p95 over the 150 seconds was 880 ms, which misses the target. 0 of 277,026 requests failed and no order was lost. With the first threshold of 600m CPU it took 137 seconds, because buyers keep their connections and new pods stay idle at first. The threshold is now 400m.

**Selling out.** 1,500 users, one event with 8,000 seats. Run it with `make sell-out`.

| | Payments all succeed | 20% of payments declined |
| --- | --- | --- |
| Orders sent | 22,326 | 21,293 |
| Accepted | 8,000 | 9,955 |
| Sold out (409) | 14,326 | 11,336 |
| Failed requests, lost orders | 0, 0 | 0, 0 |
| Payments declined | 0 | 1,955 |
| Seats sold again after a declined payment | 0 | 1,955 |
| Final confirmed, pending, reserved | 8,000, 0, 8,000 | 8,000, 0, 8,000 |
| Capacity | 8,000 | 8,000 |

A declined payment frees its seat, and the next buyer gets it. The first test had no declined payments, so it never showed this. In the second, 9,955 accepted orders are the 8,000 confirmed plus the 1,955 declined.

**Alerts during the load tests**

| Run | Alert | Correct |
| --- | --- | --- |
| Before, 100 events, 3,000 users | HighLatency | Yes, p95 in the API was 860 ms |
| Before, hot event, 3,000 users | HighLatency | Yes, 1,014 ms |
| After, hot event, 4,000 users | HighLatency | Yes, 4,733 ms |
| Jump to 4,000 users | HighLatency | Yes, 952 ms until enough pods ran |
| Every 5-minute step that passed, and the sell-out | none | Yes |

The one-minute steps that missed the target raised no alert. The alert needs more than a minute of high latency, so this is expected. An early test showed HighLatency at the start of an easy step. It was left over from the overload just before it. The test now waits until no alert is active.

**Earlier checks, run again with autoscaling on.** No request failed and no order was lost in any of them.

- Median p95 at 20 users is 21.5 ms with one API pod (limit 35.3 ms) and 16.0 ms with two (limit 31.1 ms).
- Five rollbacks with client retries off, on the reviewed code: 50,272 orders sent, 0 failed requests, 0 lost orders.
- A normal run, a deploy and a rollback: 32,822 orders sent, 0 failed requests, 0 lost orders, no alert fired.
- Every alert fired for its real fault and cleared, one more run each. Fired after: SeatCountMismatch 24 s, ApiDown 52 s, SeatCheckMissing 96 s (monitor stopped) and 81 s (query fails), MonitoringDataMissing 96 s, HighErrorRate 96 s, HighLatency 98 s, OrderBacklog 111 s, PodCrashLooping 66 s, NodeNotReady 129 s.
- No monitoring container restarted or ran out of memory.

**Only the local cluster.** Every check that changes or empties the database first compares the cluster address with the port that Docker publishes for the kind node, and refuses anything else. The name `kind-tickets` alone is not trusted. A test points that name at another server and shows that all 8 commands refuse and never contact it. The unit tests can only reach the Compose database on this machine.

**Mistakes found on the way**

- The code review found that a load step with lost orders could still say "pass", and that the jump test ignored errors. No recorded run had lost orders or errors. Both now fail, which was checked by deleting 5 orders during a run.
- The first version of the test opened a new connection for each visit. Closed connections hold a port for a minute, and the laptop ran out of its 28,232 ports at about 470 visits per second. Those runs at 3,000 users were thrown away. Buyers now reconnect after about 10 visits, and a step fails if ports run short.
- One-minute steps were too kind. Two pods passed 3,000 users for one minute with p95 310 ms, but missed the target over five.
- One run reported 0 lost orders although Locust's own counts were missing. Its result was thrown away. Missing counts now stop the test.

**Known limits.** Everything shares one machine, so these numbers are not a forecast for a real cluster. `make up` keeps the pod count when it switches autoscaling on. A plain `helm upgrade` that does so drops the API to one pod for a moment. The seat check reads every order. It took 233 ms at about 490,000 orders, and it stops working at 5 seconds, so it needs an index or an archive before the table grows about 20 times, if its time grows with the table.

## Hot event row, 28 December 2026

**Headline: 4,000 users at once, 663 orders per second, p95 42 ms, for one hot event and for 100 events alike.** This is the median of three 5-minute runs each on the final code, with the browsers closed. No request failed and no order was lost.

| 4,000 users | p95 of each run | Median p95 | p99 of each run | Orders/s | Failed requests | Lost orders | Memory swapped |
| --- | --- | --- | --- | --- | --- | --- | --- |
| One hot event | 42, 40, 43 ms | 42 ms | 67, 65, 68 ms | 663 | 0 of 1,795,431 | 0 | 5, 2, 1 MB |
| 100 events | 41, 43, 42 ms | 42 ms | 66, 69, 67 ms | 662 to 663 | 0 of 1,794,956 | 0 | 1, 21, 0 MB |

**5,000 users is not dependable.** It sometimes passes and sometimes misses, for the same code. The details are below.

Same laptop, same method and same targets as PR4. This change removes the drop in sales when too many buyers want one event.

**How long an order holds the event's row.** Postgres logged 2% of the transactions during one-minute steps. Run it with `make lock-time`.

| Mean time per order | Before, 3,000 users | Before, 4,000 users | After, 3,000 users | After, 4,000 users |
| --- | --- | --- | --- | --- |
| Wait for the row, and seat `UPDATE` | 7.01 ms | 16.81 ms | | |
| Row held, from the end of `UPDATE` to the end of `COMMIT` | 1.50 ms | 1.27 ms | | |
| Of that, Postgres waits for the API to send `COMMIT` | 1.17 ms | 0.94 ms | none | none |
| Of that, `COMMIT` writes to disk | 0.41 ms | 0.42 ms | | |
| Wait for the row, `UPDATE` and `COMMIT` together | 8.51 ms | 18.08 ms | 0.66 ms | 0.85 ms |
| Orders sampled | 699 | 891 | 697 | 932 |

After the change Postgres logs one time for both statements, so the parts are not known. The row is held for less than that time. Before, the parts add up to a little more than the whole, because the log's clock has steps of 1 ms.

**The cause.** The seat update was already the last work of the order. The row then stayed locked while Postgres answered, the API read the answer, and the API sent `COMMIT`. That took more than twice as long as the write to disk.

**The fix.** The API sends the seat update and `COMMIT` in one message. It cannot look at the result of the update first, so the constraint `never_oversold` now stops the last seat from being sold twice. If it fails, Postgres undoes the order as well, and the buyer gets a 409. A sold out event is normally noticed before the update, without waiting for the row. The worker returns the seat of a declined payment in the same way.

**One hot event, before and after.** 5 minutes per step, one run each. No request failed, no order was lost and nothing sold out in any of them.

| Users | | Result | p50 | p95 | p99 | Orders/s | Lock waits | Postgres cores | Cores per API pod |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 3,000 | before, median of 3 runs | pass | 12 | 65 ms | 99 | 497 | 3.5 | 1.63 | 0.59 to 0.70 |
| 3,000 | after | pass | 8 | 47 ms | 67 | 497 | 0 | 1.03 | 0.59 to 0.66 |
| 4,000 | before | missed | 1,600 | 4,200 ms | 5,700 | 367 | 14.4 | 3.59 | 0.40 to 0.45 |
| 4,000 | after | pass | 9 | 39 ms | 66 | 663 | 0.1 | 1.33 | 0.69 to 0.85 |
| 5,000 | before | missed | 2,400 | 4,400 ms | 5,900 | 380 | 17.4 | 3.44 | 0.45 to 0.52 |
| 5,000 | after | pass | 100 | 360 ms | 560 | 787 | 0.2 | 2.10 | 0.91 to 1.11 |

Sales now rise with the load instead of dropping. At 5,000 users the API pods are the limit, at up to 1.1 cores each, as with 100 events. That pass is one run at the edge. 4,000 users is the load to rely on.

The table shows the code before two last safety fixes, which are described under "Order safety". The headline runs include them.

**No limit on waiting requests.** It was planned only if sales still dropped under overload. They do not up to 5,000 users, and fewer than one session waits for the row. More than 5,000 users on one event was not tested.

**A planned sale.** `make prepare-sale` runs 6 API pods from then on, and `make end-sale` goes back to at least 2. The command waits until the pods are ready, and refuses more pods than Postgres has connections for. Each jump goes from 0 to 4,000 users in 20 seconds on 100 events and lasts 150 seconds, three runs each, taken in turn.

| | p95 of each run | Median p95 | Orders/s | HighLatency fired | Failed requests, lost orders |
| --- | --- | --- | --- | --- | --- |
| `make autoscale`, starts with 2 pods | 1,500, 1,200, 2,400 ms | 1,500 ms | 486 to 589 | every run | 0, 0 |
| `make planned-sale`, starts with 6 pods | 150, 41, 51 ms | 51 ms | 656 to 663 | never | 0, 0 |

The PR4 jump had p95 880 ms in its one run. Another run of the same code gave 1,400 ms, so one run says little here. The next `make up` also goes back to 2 pods, so it must not run between `make prepare-sale` and the sale.

**Selling out**, with 1,500 users, 8,000 seats and 20% of payments declined: 21,376 orders sent, 9,976 accepted, 11,395 sold out, 0 failed requests, 0 lost orders. Payments paid 8,000, declined 1,976. Those 1,976 seats were sold again. Final count: confirmed 8,000, pending 0, reserved 8,000, capacity 8,000.

**100 events at 5,000 users is not a dependable pass.** This change does not touch that limit, but the check gave p95 850, 700 and 320 ms in three 5-minute runs, against 370, 480 and 380 ms in PR4. So the old and the new code ran in turns, 180 seconds each with 6 pods, in the order shown by the run numbers.

| | p95, with the run number | Passed |
| --- | --- | --- |
| Old code | 1,500 (1), 720 (4), 630 (5), 1,000 ms (8) | 0 of 4 |
| New code | 1,400 (2), 1,400 (3), 320 (6), 390 ms (7) | 2 of 4 |

The old code missed as well, so this change is not the cause. A browser was open and the laptop was swapping memory during these runs. That is the likely cause, but it was not tested on its own. No request failed and no order was lost. 4,000 users passed in PR4 with p95 43 ms and has room to spare.

**Order safety.** Tests that break the seat update on purpose found two gaps in this change before it was merged. Both are fixed.

| Case | Result |
| --- | --- |
| The seat update changes no row | Was committed without a seat. Now the order is undone, and the reply is a 500 |
| Another constraint fails | Was reported as sold out. Now a 500. Only `never_oversold` gives a 409 |
| Another database error | Never a 409. The reply is a 500, or a 503 if the database is unavailable |
| After any failed update | The same connection goes back to the pool with no open transaction, and takes the next order |
| The connection drops during `COMMIT`, after Postgres committed | The buyer gets a 503. A retry with the same key returns the one original order |
| The connection drops before `COMMIT` arrives | The buyer gets a 503, nothing is stored, and a retry creates one order |

**The planned sale test cleans up after itself.** A review found that `make planned-sale` left 6 pods running when its load test failed, and could pass without checking that the pods go away. Now `make end-sale` always runs, and the test refuses to start during a prepared sale. On the cluster, stopping the test in the middle of the load set the minimum back to 2 at once, and 2 pods were left after 141 seconds.

**MonitoringDataMissing during the combined outage is correct.** The alert test stops every API pod and every worker together, and this alert fired as well. Prometheus recorded it with the source `worker`. With no worker running there is no worker data, so it should fire. OrderBacklog or ApiDown shows the cause.

**Checks run again on the final code**

- 82 tests pass. Five deliberate breaks of the order rules each made a test fail. Removing the early look at a sold out event does not, because it only saves waiting. The constraint still refuses the order.
- Sell-out with 20% of payments declined: 21,366 orders sent, 9,946 accepted, 11,420 sold out, 0 failed requests, 0 lost orders. Payments declined 1,946, and those seats were sold again. Final count: confirmed 8,000, pending 0, reserved 8,000, capacity 8,000.
- `make planned-sale`: p95 45 ms, 0 failed requests, 0 lost orders, and 2 pods at the end.
- 200 buyers for 100 tickets: 100 orders, 100 sold out, 0 failed.
- A worker killed during 8 payments: all 8 were confirmed on the second attempt, with one payment each.
- Deleting a pod, a deploy, and a deploy with a rollback: 38,592 orders sent, 0 failed requests, 0 lost orders.
- Five rollbacks with client retries off: 50,236 orders sent, 0 failed requests, 0 lost orders.
- Before the two safety fixes: every alert fired for its real fault and cleared, a normal run raised no alert, and median p95 with 20 users was 22.7 ms with one API pod and 18.3 ms with two.

**Mistakes found on the way**

- The first version used the driver's pipeline and passed every test, but a trace of the messages showed that it still waited before `COMMIT`. The test that reads this trace was added then, and failed on that version.
- The second version fixed that, but its pipeline used about a third more of the API's CPU per order in a small benchmark, 0.35 ms against 0.26 ms. The API's CPU is the next limit, so the pipeline was dropped. The final version uses no more than the old code.

## PR5 incident bot, 28 and 29 December 2026

The local cluster, with real faults. Most runs used a fake GitHub on the laptop. One run used the real one. Run `make incidents` and `make laptop` to repeat them.

**From a fault to an issue**

| Fault | Runs | Fault to alert | Fault to issue | Repair to closed issue |
| --- | --- | --- | --- | --- |
| Every payment worker stops | 3 | 113, 99, 98 s | 118, 105, 113 s | 85, 113, 118 s |
| Prometheus stops | 5 | no alert can fire | 162, 132, 162, 147, 122 s | 30, 45, 15, 45, 57 s |
| The bot stops, seen by the check as a systemd service | 1 | no alert is needed | 141 s | 15 s |

The last run of the first two rows is the one with the real GitHub. There the issue came 14 seconds after the alert, and 5 and 6 seconds after it with the fake one. The target is 60 seconds. Most of the time before an alert is the alert's own waiting time. The outside check waits until the heartbeat is 3 minutes old, and a heartbeat can already be a minute old when the fault begins.

**When a part is down, nothing is lost**

| Case | Runs | Result |
| --- | --- | --- |
| GitHub is down for a whole incident | 2 | Issue opened and closed 5 and 20 s after GitHub was back |
| The bot is down when an alert fires | 2 | Issue opened 5 and 3 s after the bot was back |
| The bot is down for a whole incident | 2 | Closed issue there 16 and 21 s after the bot was back, found in the history of Prometheus |
| An alert repeats | 2 | One issue, with the count of notifications |
| Prometheus stops for 5.5 minutes while an alert fires | 2 | One issue, which stayed open until the real repair |
| GitHub answers 401 to the token | 3 | Desktop notification after 101 s each time. Alert after 170, 179 and 165 s |
| `make pause` for 4 minutes, then `make resume` | 3 | No issue. The heartbeat was back after 92, 87 and 97 s |

Both full runs made 6 faults and 6 issues, all closed at the end. With the real GitHub, two faults opened one issue each, and both closed. The first run of each row used an earlier build of the bot. The last fake run and the real run used the final one. The time for the 401 depends on the bot, which tests its token every 5 minutes, so it can take up to 6 minutes.

The outside check cannot notice that the laptop is off. The other limits are in the [incident process](incident-process.md#what-this-cannot-detect).

**Other checks on the final bot**

- 129 tests pass.
- Every alert fired for its real fault and cleared. A normal run, a deploy and a rollback raised no alert, with 35,900 orders, 0 failed requests and 0 lost orders.
- Five rollbacks with retries off: 0 failed requests in 52,292 orders. Deleting a pod, a deploy, and a deploy with a rollback: 0 failed requests in 30,210 orders. No order was lost.
- The token is only in the private file on the laptop and in one Secret of the local cluster. It is not in the git history, the logs, the Helm values or the issues.

**Known limit**

The webhook of the bot has no password, so a program inside the cluster could send it a false alert. That is acceptable for a local cluster with one user. It needs a network policy before the bot runs on AWS.

**Mistakes found on the way**

- The outside check never got a heartbeat, because of one `kubectl` option. Its issue still opened when Prometheus stopped, so only the missing recovery showed it. The live test now first checks that a healthy cluster is quiet.
- Stopped workers opened two issues, OrderBacklog and MonitoringDataMissing. The second is now held back.
- The bot closed an incident when Alertmanager said so. A review showed that this can be wrong: Alertmanager also reports the end when Prometheus stops, and sometimes reports none. The bot now asks Prometheus.
- A token that can read but not write was not reported. Neither was a bot that could not save alerts.
- Test faults could become real issues, for example when the terminal was closed during a test. The tests now use a fake GitHub and clean up after a signal, and `make up` repairs what a hard kill leaves.
- `make up` named the image after 12 characters of its hash. One hash had only digits. Helm read it as a number, changed it, and no new pod could start. This was possible since PR2, in about 1 of 280 builds. The name now starts with `build-`.
- The rollback check failed once because of container restarts. `make pause` had caused them. The check now counts only restarts that happen while it runs.

## PR8 incident drills, 28 December 2026 UTC

The local cluster, with real faults during sales and real GitHub issues. Each row is one run. A script did each repair with commands from the runbook only and without a pause to think, so a person needs longer.

| Drill | Time to detect | Time to recover | Failed requests before retries | Accepted orders lost |
| --- | --- | --- | --- | --- |
| [Bad release](incidents/bad-release.md) | 96 s | 225 s | 17,665 of 51,563 | 0 of 37,884 |
| [Connections run out](incidents/connections.md) | 86 s | 231 s | 186 of 174,422 | 0 of 204,704 |
| Connections run out, after the fix | 96 s | 255 s | 190 of 164,214 | 0 of 194,621 |
| [Workers stop](incidents/worker-stop.md) | 100 s | 139 s | 0 of 37,983 | 0 of 41,976 |
| Workers stop, second run | 111 s | 226 s | 0 of 53,713 | 0 of 57,682 |
| [Node lost](incidents/node-lost.md) | 137 s | 176 s | 0 of 43,631 | 0 of 47,599 |

The node was stopped cleanly with `docker stop`, which is not a power cut. Why the second backlog took longer to clear is unexplained. The time to detect ends when GitHub created the issue. An earlier version of this table had 4 to 10 seconds more, because the script saw each issue later.

The targets are 5 minutes to detect and 15 minutes to recover. No drill missed them. Each drill opened an issue, and every issue closed. The fix added an alert that names the missing connections. In 2 of 3 later rehearsals it was the second alert, after HighLatency. The seat counts were correct each time. The connection drill ran with 200 users and the others with 20.

A failed request is not a lost order. The buyer got no order and no seat was taken. In the bad release drill 17,661 buyers had no order after one retry, and in the connection drill 32 and 9.

**Disruption budget.** `make drain` puts every API pod on one node and drains it during sales, with retries off. In the last run the budget held back an API pod 6 times, at least 3 API pods stayed ready, and 0 of 5,484 orders failed. An earlier run with 2 API pods had 0 failures in 3,333 orders and at least 1 ready pod.

**Other checks on the final code**

- All 150 tests pass, and 20 of 20 full background runs passed after the fix below, with the 148 tests of that time. One full run in the first round had one failure, and its name was not kept. In 20 more full runs, all started in the background, the same single test failed every time: `test_the_sale_always_ends[SIGINT--2]`. A shell starts background jobs with Ctrl+C ignored, and the test needs Ctrl+C. It failed in 5 of 5 background runs and passed in 5 of 5 foreground runs. The first failure was also a background run, so this explains it. The test is fixed. The product was not affected.
- Every fault can be started twice and cleared twice on the cluster. A drill that is killed puts the system back.
- Every alert fired for its real fault and cleared. DatabaseConnectionsHigh is not in `make alerts`. Its real fault is the connection drill.
- A normal run, a deploy and a rollback raised no alert, with 36,317 orders, 0 failed requests and 0 lost orders.

**Mistakes found on the way**

- The first rehearsal of the bad release rolled the bot back to the real GitHub and opened a real issue, [#9](https://github.com/ryugA17/ticket-sales-devops/issues/9). A rehearsal now rolls back to the release with the fake one.
- The first rehearsal of the lost node stopped a node without an API pod, so it proved little. The drill now spreads the pods first.
- The first version of `make fault-clear` saved the number of the good release. A review showed that it could later undo a newer deploy. It now looks for the release of the drill in the Helm history.

## Test orders after each deploy, 29 December 2026

The local cluster. After each install and upgrade, Helm runs a job that places 5 orders through the API and waits until a worker has paid them. If one fails or 30 seconds pass, Helm brings the last release back.

**The bad release drill, before and after.** The same fault and the same 20 users, one run each. The last column is one rehearsal after the change.

| | Before | After | Rehearsal after |
| --- | --- | --- | --- |
| Failed requests before retries | 17,665 of 51,563 | 8,358 of 45,386 | 8,697 of 42,375 |
| Bad release noticed | 96 s, by the alert | 54 s, by the test orders | 55 s, by the test orders |
| Issue opened | 96 s | 107 s | 106 s |
| Recovered | 225 s | 177 s | 175 s |
| Accepted orders lost | 0 | 0 | 0 |

Buyers still saw errors for 51 seconds, because the test orders come after the rollout. The issue does not open sooner. The [report](incidents/bad-release.md#the-drill-again-with-test-orders) has the details.

**On a new cluster the rollback was faster.** The README was followed in a fresh clone on a new, empty cluster. `make up` took 436 s there, downloads included. One rehearsal of the drill gave:

| | Cluster in use for two days | New cluster |
| --- | --- | --- |
| Failed requests before retries | 8,358 of 45,386 | 1,971 of 35,731 |
| Bad release noticed | 54 s | 18 s |
| Recovered | 177 s | 134 s |
| First to last failed request | 51 s | 15 s |
| Pods ready until Helm starts the test orders | 42 s | about 4 s |

So 51 s is not a fixed cost of the rollout. Both clusters had 2 API pods. On the older one, Helm still saw the API deployment as in progress long after its pods were ready. A normal deploy there took 54 s, against 15 s on the new one. Why is unexplained.

**Good releases still deploy without failed orders.** `make live-cluster` on the final code, with retries counted separately:

| Change | Orders sent | Failed before retries | Lost |
| --- | --- | --- | --- |
| Delete one API pod | 2,398 | 0 | 0 |
| Deploy the API and the workers | 10,520 | 0 | 0 |
| Deploy with a migration, then roll back | 19,428 | 0 | 0 |

A worker that crashes on startup was rolled back by Helm, and the 3 healthy workers kept running.

**What test orders do not touch.** They belong to event 0, which is not for sale. A request for it needs a key that only the cluster knows, and everyone else gets a 404. The sales metrics, the backlog, the seat check and the alerts leave the event out. The job removes its orders when it ends. A test checks each of these points.

**Limits**

- `helm upgrade --no-hooks` skips the test orders. `make prepare-sale`, `make end-sale` and some checks do that, because they change no code.
- The first install has no release to go back to, so a failure leaves it as it is.
- The payments are simulated, and a test order skips even that. A broken payment provider would not be noticed.
