# Ticket sales, run like a production service

A small service that sells event tickets, and everything around it: deploys, monitoring, load tests, autoscaling and practised incidents. Ticket sales have sudden rushes and one rule that is easy to check. **It must never sell more tickets than an event has.**

Everything here runs on one laptop, on a local Kubernetes cluster, and costs nothing. The users are simulated and so are the payments.

**Not built yet:** Terraform and k3s on AWS EC2. Nothing in this repository has run on AWS.

## Main results

All numbers come from [docs/results.md](docs/results.md), which also has the methods, the failed attempts and the mistakes.

| What | Result |
| --- | --- |
| Load to rely on | 4,000 users at once, 663 orders per second, p95 42 ms. Median of three 5-minute runs |
| Failed requests and lost orders in those runs | 0 of 1,795,431 requests, 0 orders lost |
| One hot event at 4,000 users, before and after a fix | 367 orders per second, then 663 |
| Sell-out with 20% of payments declined | 8,000 seats, exactly 8,000 confirmed orders |
| Deploy the API and the workers during sales | 0 of 10,520 orders failed |
| Five rollbacks during sales, retries off | 0 of 52,292 orders failed |
| A bad release that fails every order | Rolled back by itself. Noticed after 54 s, recovered after 177 s, in one run |

A load passes when p95 for `POST /orders` is below 500 ms, at most 0.5% of requests fail, and no order stays unpaid for 30 seconds.

![Grafana dashboard during a run with 20 users, a few minutes after the alert tests](docs/images/dashboard.png)

## How it works

```mermaid
flowchart TB
  buyers([Buyers, simulated]) -->|POST /orders| api
  subgraph cluster [Local Kubernetes cluster, kind]
    subgraph appnodes [Two app nodes]
      api[API, 2 to 6 pods]
      worker[Payment workers, 3 pods]
    end
    subgraph infra [Infra node]
      db[(Postgres)]
      monitor[Seat check]
      prom[Prometheus, Loki, Grafana]
      am[Alertmanager]
      bot[Incident bot]
    end
    api -->|store order, take seat| db
    worker -->|claim order, store payment| db
    monitor -->|compare seats and orders| db
    prom -->|collect metrics| api & worker & monitor
    prom --> am --> bot
  end
  bot -->|open and close| issues([GitHub issues])
  outside[Outside check, on the laptop] -->|heartbeat still fresh?| bot
  outside --> issues
```

1. The API stores an order and takes its seat in one database transaction. A database constraint refuses the seat after the last one. Sending an order twice with the same key gives one order.
2. A worker claims the order, takes the simulated payment and confirms it. If the worker dies, another one takes over. A declined payment frees the seat.
3. The seat check compares the seats with the orders all the time. A difference is the most serious alert.
4. Each alert links to a [runbook](docs/runbooks) and opens a GitHub issue. The bot closes the issue when Prometheus says that the fault is over.
5. Each deploy places 5 test orders. If they fail, Helm brings the last release back.

Built with Python, FastAPI, Postgres, Docker, Kubernetes, Helm, Prometheus, Grafana, Loki, Locust and GitHub Actions.

## Run it locally

You need Linux, Docker with Compose, [kind](https://kind.sigs.k8s.io), kubectl, Helm 4, [uv](https://docs.astral.sh/uv/) and make. With monitoring, the cluster used about 4 GB of memory after a short load. The load tests stop when less than 2 GB is free.

```bash
git clone https://github.com/ryugA17/ticket-sales-devops.git
cd ticket-sales-devops
make up      # create the cluster and install everything. The first time took 436 seconds
```

Create an event with 100 seats. The command prints its number, which is 1 for the first event. Then buy a ticket:

```bash
kubectl --context kind-tickets exec deploy/api -c api -- tickets seed --capacity 100

curl -X POST http://127.0.0.1:8080/orders \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: my-first-order' \
  -d '{"event_id": 1, "user_id": "me"}'

curl http://127.0.0.1:8080/events/1
```

| Command | What it does |
| --- | --- |
| `make up` | Deploy a change |
| `make test` | The tests, against a real Postgres |
| `make live-cluster` | Delete a pod, deploy and roll back while users buy |
| `make dashboard` | Open Grafana on http://127.0.0.1:3000 until Ctrl+C |
| `make capacity` | Raise the load until a target is missed, about 35 minutes. Deletes all events and orders |
| `make drill NAME=bad-release ARGS=--fake` | A whole incident drill, without opening a real issue |
| `make down` | Delete the cluster and its data |

For Grafana, the user is `admin`. This prints the password:

```bash
kubectl --context kind-tickets get secret -n monitoring grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d
```

**Real GitHub issues are optional.** Without a token, everything else works. To use your own fork:

1. Keep the name `ticket-sales-devops`, because the code contains it.
2. Turn on Issues in the settings of the fork. GitHub turns them off in a new fork, and the bot does not notice that.
3. In a clone of the fork, put your GitHub name in the code, deploy it, and give the bot a token that can write issues:

```bash
git grep -l ryugA17 -- app deploy | xargs sed -i 's/ryugA17/YOUR-NAME/g'
make up && make github-token
```

**The outside check is off until you start it** with `make outside-check`. It needs the token too.

## Incident drills

Each drill caused a real fault during sales and opened a real GitHub issue. The targets were 5 minutes to detect and 15 minutes to recover. Every drill met them, and no accepted order was lost.

| Drill | Detected after | Recovered after | Failed requests before retries |
| --- | --- | --- | --- |
| [Bad release](docs/incidents/bad-release.md) | 96 s | 225 s | 17,665 of 51,563 |
| Bad release, with test orders | 54 s | 177 s | 8,358 of 45,386 |
| [Database connections run out](docs/incidents/connections.md) | 86 s | 231 s | 186 of 174,422 |
| [Workers stop](docs/incidents/worker-stop.md) | 100 s | 139 s | 0 of 37,983 |
| [Node lost](docs/incidents/node-lost.md) | 137 s | 176 s | 0 of 43,631 |

- **A script did the repairs**, with commands from the runbooks and without a pause to think. A person needs longer. In the second bad release drill, Helm did the repair.
- **The bad release comparison is one run each**, and so is every other row. On a new cluster, one rehearsal with test orders was faster, with 134 s to recover and 1,971 of 35,731 requests failed. Why is unexplained.
- The workers were stopped a second time, and recovery took 226 s. Why that backlog took longer is unexplained.
- **The node was stopped cleanly**, which is not a power cut.
- **In the second bad release drill, the test orders noticed the fault.** The issue opened after 107 s, which is not sooner than before.

The [incident process](docs/incident-process.md) has the severity levels and the steps.

## Known limits

- **One laptop runs everything**, the load test included. The numbers are not a forecast for a real cluster.
- **5,000 users is not dependable.** The same code sometimes passes and sometimes misses.
- **A sudden rush needs preparation.** With 2 API pods, a jump to 4,000 users had a median p95 of 1,500 ms. With `make prepare-sale` before it, the median was 51 ms.
- **A bad release still reaches buyers**, because the test orders run after the rollout. Orders failed for 51 seconds in the real drill, and for 15 seconds on a new cluster.
- **Postgres is a single pod** without a replica or a backup.
- **Nothing stops a setting that uses too many database connections.** The [safe limit is 45](docs/runbooks/DatabaseConnectionsHigh.md#the-safe-limit), and [#16](https://github.com/ryugA17/ticket-sales-devops/issues/16) is open for this.
- **Nobody is told when the laptop is off**, because the outside check runs on it too.
- There are no user accounts and no HTTPS.

## Where things are

| Path | What |
| --- | --- |
| `app/` | The API, the worker, the monitor, the incident bot, tests and live checks |
| `deploy/` | The Helm chart, the cluster, monitoring and the deploy script |
| `docs/` | [Results](docs/results.md), [plan](docs/plan.md), [incident process](docs/incident-process.md), runbooks and drill reports |
