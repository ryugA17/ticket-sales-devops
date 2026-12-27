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
