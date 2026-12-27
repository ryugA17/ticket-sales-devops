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
