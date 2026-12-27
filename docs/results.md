# Results

## PR1 baseline, 27 December 2026

**Median p95 for `POST /orders` with 20 users is 24.3 ms.** The three runs gave 27.2, 24.3 and 22.7 ms. The limit is 500 ms.

- Run it with `make baseline`. Each run lasts 15 seconds after a 3 second warm-up and has about 2,650 samples.
- Each user waits a random 50 to 150 ms between orders. All users buy from one event with a million tickets.
- The rate was about 178 orders per second. Every reply was 201, and the database held one order for each reply.
- Machine: 24 cores, 15 GB of RAM, Docker 29.10.2, Compose stack with one API process, one worker and Postgres 18.
- Code: the commit that adds this file.

**What limits it.** The waiting time between orders limits the rate, so this is not the maximum throughput. In a separate profiling run, the single API process used 56 to 66% of one core and Postgres used about 24%. Requests queue for that one Python process. The load script used about 45% of a core, so a small part of the latency may be its own.

**Known gap for PR4.** One worker finishes about 18 orders per second, because each fake payment takes 50 ms and it handles one order at a time. At 178 orders per second a backlog grows, and orders miss the 30 second target. No seat count was wrong. PR4 must scale the workers as well as the API.
