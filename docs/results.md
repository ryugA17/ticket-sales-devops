# Results

## PR1 baseline, 27 December 2026

**Median p95 for `POST /orders` with 20 users is 20.5 ms.** The three runs gave 20.5, 21.5 and 20.0 ms. The limit is 500 ms. This replaces 24.3 ms, measured before the code review fixes. The two versions were not measured side by side, so this is not a claimed speedup.

- Run it with `make baseline`. Each run lasts 15 seconds after a 3 second warm-up and has about 2,690 samples.
- **User wait time:** each user waits a random 50 to 150 ms, 100 ms on average, after each reply before ordering again. All users buy from one event with a million tickets.
- **Offered load:** about 179 orders per second. That is what 20 users with this wait time send. It is not the maximum capacity, which PR1 did not measure. Every reply was 201, and the database held one order for each reply.
- Machine: 24 cores, 15 GB of RAM, Docker 29.10.2, Compose stack with one API process, one worker and Postgres 18.
- Code: the commit that adds this file.

**What the profile shows.** In a separate run before the review fixes, the API process used 56 to 66% of one core, Postgres about 24% and the load script about 45%. None of them was at its limit, so this does not show which one would limit a higher load. PR4 raises the load until a target is missed and finds the limit then.

**Known gap.** One worker finishes about 18 orders per second, because each fake payment takes 50 ms and it handles one order at a time. At 178 orders per second a backlog grows, and orders miss the 30 second target. No seat count was wrong. PR2 lets a worker take several payments at once. PR4 covers scaling.

## PR2 on local Kubernetes, 27 December 2026

Same machine, users and wait time as PR1. The cluster is kind with one control plane and three workers, running on the same machine as the load script.

**Latency.** The limit for one replica is 35.5 ms, which is the PR1 median plus 15 ms.

| Setup | Median p95 | Three runs | Offered load |
| --- | --- | --- | --- |
| PR1 on Compose | 20.5 ms | 20.5, 21.5, 20.0 | 179/s |
| PR2 on Compose, one worker with 8 slots | 21.2 ms | 21.2, 22.1, 20.3 | 179/s |
| PR2 on kind, one API replica | 23.0 ms | 22.2, 25.6, 23.0 | 177/s |
| PR2 on kind, two API replicas (normal) | 16.4 ms | 16.2, 16.4, 17.0 | 181/s |

**Worker speed.** One replica with a 50 ms payment, a full backlog and no API traffic. One 10 second sample per setting. Run it with `make worker-rate`.

| Payments at once | Orders finished per second |
| --- | --- |
| 1 | 18 |
| 8 | 138 |
| 16 | 276 |

The payment time sets the rate: 16 slots at 50 ms cannot pass 320 per second. The chart uses 2 replicas with 16 slots, about 550 per second if both scale alike, which was not measured. One replica alone still finishes more than the 179 per second that arrive. In the kind runs, at most 48 orders were pending and none for more than 0.25 seconds. On Compose, one worker with 8 slots fell behind, so the default is now 16.

**Database connections.** The most seen was 27. The worst case during a deploy is 45: 3 API pods with 10, 3 worker pods with 4, and 3 for migration and waiting pods. Postgres allows 100 and keeps 3 of them for administrators.

**Changes under load.** 20 users kept buying during each change. Run it with `make live-cluster`.

| Change | Orders | Failed on first try | Failed after one retry | Oldest pending order |
| --- | --- | --- | --- | --- |
| Delete one API pod | 1,873 | 0 | 0 | 0.22 s |
| Deploy API and workers | 1,922 | 0 | 0 | 0.24 s |
| Deploy with a migration, then `helm rollback` | 3,293 | 1 | 0 | 0.24 s |

Every order was confirmed on its first claim. The one failure was a closed connection. Its retry used the same key and created one order.
