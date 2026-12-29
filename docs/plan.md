# DevOps project plan: ticket sales service, k3s on AWS EC2

## Context

The goal is a portfolio project that covers AWS, Kubernetes, Terraform, Docker, Python and incident management. It takes one small product through the full loop: build, deploy, add simulated users until it breaks, detect the failure, fix it, and write it up.

The product sells tickets for events. Ticket sales have sudden traffic spikes and one rule that is easy to check: the service must never sell more tickets than the event has.

Decisions already made: AWS only, portfolio use, simulated users, everything proven locally first.

## Zero cost rules

These override every other line in this plan.
- The project costs nothing. No paid tools, no trials that need a card, no domain names, no payment method added to GitHub.
- AWS is used only on a Free account plan. Never upgrade it or ask for an upgrade. Never join AWS Organizations, Control Tower or the Partner Network, because each one upgrades the account automatically.
- If the free plan is unavailable, or sign-up demands a card, skip every apply and only validate the Terraform.
- Before any apply, show the Terraform plan, account plan type, credits left and expected credit use. Then wait for a yes.
- Destroy everything after each session and check that nothing is left.
- README and resume text say "k3s on AWS EC2". They never claim EKS or RDS. If the apply was skipped, they say the Terraform was validated and not deployed.

Starting point: `/home/ryuga/Documents/dev-ops` is empty and is not a git repository. The machine has 24 cores, 15 GB of RAM and 83 GB of free disk. `git`, `gh`, `uv` and Python 3.14 are installed. Docker, kubectl, kind, Helm, Terraform and the AWS CLI are not.

## Design

```
Locust users -> load balancer -> API pods (FastAPI) -> Postgres <- worker pods
                                    |                                |
                                    +---- Prometheus, Loki, Grafana -+
                                                  |
                                            Alertmanager -> incident bot -> GitHub issue
```

| Area | Choice | Reason |
| --- | --- | --- |
| App | Python, FastAPI, one image with `api` and `worker` commands | One build to test and release |
| Data and queue | Postgres. The worker claims orders with `FOR UPDATE SKIP LOCKED` | No separate queue service. Works the same on kind and k3s |
| Local cluster | kind with one control plane and three workers | Free, and a worker can be stopped for the node-loss drill |
| Packaging | One Helm chart with `values-local.yaml` and `values-aws.yaml` | `helm rollback` is the release undo step |
| Cloud | Terraform, one EC2 instance running k3s, Postgres in the cluster, ECR | Fits a Free account plan. No EKS, RDS, NAT gateway or load balancer |
| Cloud access | GitHub Actions sends deploy commands through AWS Systems Manager | No SSH or Kubernetes API port is open to the internet |
| CI/CD | GitHub Actions, with OIDC login to AWS | No stored AWS keys |
| Monitoring | kube-prometheus-stack and Loki | Metrics, alerts, dashboards and logs from crashed pods |
| Load | Locust | Test users are written in Python |

**Data shape**
- `events(id, name, capacity, reserved)`, with a check that `reserved` is between 0 and `capacity`.
- `orders(id, event_id, user_id, status, idempotency_key unique, claimed_at, attempts, created_at)`. Status is `pending`, `confirmed` or `failed`.
- `payments(order_id primary key, result)` stands in for the payment provider. One order has one result, however many times it is asked.

**Order rules**
- Create, in one transaction: insert the order with `ON CONFLICT (idempotency_key) DO NOTHING`, then reserve the seat. If the key exists, return the original order, even after sell-out. If no seat is left, roll back and return 409. A simultaneous request with the same key waits on the unique index, then returns the first order. The same key with a different event or user returns 422.
- Claim: a short transaction sets `claimed_at` and adds 1 to `attempts`, then commits. Payment runs with no transaction open. An expired claim can be taken again.
- Finish: one transaction moves the order out of `pending` with `WHERE status = 'pending'`. Only the transaction that changes that row to `failed` releases the seat.
- After 5 attempts, the worker records the payment as cancelled if it has no result yet. It then follows the stored result, so a paid order is never failed.
- Seat check: `pending + confirmed` equals `reserved`, and never exceeds `capacity`. One SQL query checks it, for tests, alerts and load runs.

**Service targets**, used by the alerts and the load tests
- At least 99.5% of requests succeed. Sold out (409) counts as success.
- p95 latency for `POST /orders` stays under 500 ms.
- 95% of orders leave `pending` within 30 seconds.
- Oversold tickets: always 0.

**Left out:** Azure, EKS, RDS, Secrets Manager, HTTPS on AWS (it needs a domain), Argo CD, a service mesh, tracing, multi-region, user accounts, real payments and a web front end.

## Repository layout

```
app/              API, worker, migrations, tests, Dockerfile
deploy/chart/     Helm chart, values files, alert rules, dashboards
infra/            one Terraform stack: network, EC2 with k3s, ECR, GitHub OIDC role
load/             Locust users and stepped load profile
docs/runbooks/    one per alert
docs/incidents/   one report per drill
Makefile          up, down, test, load, fault, cloud-up, cloud-down
```

## Setup, needs you

- [ ] Install Docker, kubectl, kind, Helm, Terraform and AWS CLI v2. This needs `sudo`.
- [x] Git identity chosen, see Start. `gh` is already logged in. The repository starts private.
- [ ] Only after all local work and drills pass: an AWS Free plan account with MFA on the root user. It lasts six months or until the credits run out, so do not open it early. Only people who have never had an AWS account qualify.

## Order of work

```
PR1 app -> PR2 cluster -> PR3 monitoring -+-> PR4 load and scaling -+-> PR8 drills -> PR6 Terraform -> PR7 cloud run
                                          +-> PR5 incident bot -----+
```

PR ids are unchanged, but PR8 now lands before PR6. PR5 can run beside PR4. Each PR merges only when its checks pass. Performance results go in `docs/results.md` with the commit and machine used. All results report failed requests before retries separately from lost orders.

**GitHub Actions limit.** A private repository on GitHub Free includes $12 of compute a month, about 2,000 minutes on the 2-core Linux runner. With no payment method, GitHub blocks runs when it is used up. Lint and unit tests run on each PR. The kind install runs only when the chart or image changes. Superseded runs are cancelled, and no large artifacts are uploaded.

## Schedule

| Work | Done by |
| --- | --- |
| PR1 | 30 December 2026 |
| PR2 and PR3 | 3 January 2027 |
| PR4 and PR5 | 8 January 2027 |
| PR8 | 13 January 2027 |
| PR6 and PR7 | 18 January 2027 |
| README | 20 January 2027 |

If the work is late, simplify the incident bot first, then run 2 drills instead of 4. If AWS is not finished by 18 January, ship with validated Terraform.

## Commit rules

You are the only author of every commit. Commits and pull requests have no Claude co-author or session lines.

### PR1. App, image and CI
Files: `app/`, `Makefile`, `.github/workflows/ci.yml`
- [x] Build `POST /orders`, `GET /orders/{id}`, `GET /events/{id}`, `/healthz`, `/readyz` and `/metrics`, plus the worker. The image runs as a non-root user.
- [x] Unit, against real Postgres, each ending with the seat check:
  - a retry after sell-out returns the original order, and two simultaneous requests with one key create one order
  - a failed payment releases its seat once, even when the finish step runs twice
  - a worker killed during payment leaves an order that another worker finishes after the claim expires
  - two workers on one order give one payment result and one status change
- [ ] CI also runs ruff and a Trivy image scan.
- [x] Live: with Docker Compose, 200 parallel buyers for 100 tickets give exactly 100 orders and 100 sold-out replies. Then kill the worker container during payment, and every order still finishes.
- [x] Perf: record the median p95 of 3 runs for `POST /orders` at 20 users as the first baseline. Fails above 500 ms.

### PR2. Local Kubernetes
Files: `deploy/chart/`, `Makefile`, CI
- [x] Chart with API and worker deployments, a migration job, probes, resource requests and limits, a disruption budget and in-cluster Postgres. Postgres is pinned to one worker, because its local volume cannot move.
- [x] The migration is a normal Job named by release revision, not a pre-install hook, because Postgres is in the same chart. It waits for Postgres. App pods wait for the schema version they need.
- [x] Migrations stay backward compatible: add first, remove in a later release. `helm rollback` does not undo them, so an older image accepts a newer schema, and its migration job succeeds without changes.
- [x] API replicas prefer different nodes. Not-ready and unreachable tolerations are 30 seconds.
- [x] One kind worker is labelled `infra` for Postgres, metrics-server and later monitoring and the bot. The other two run the app.
- [x] `make up` installs a pinned metrics-server on kind.
- [x] Unit: `helm lint` and schema validation in CI, plus an install on kind.
- [x] Live: `make up` works from a clean machine and an order reaches `confirmed`. Deleting an API pod during traffic causes no failed orders.
- [x] Live: roll back one release after a migration. The older version still takes orders.
- [x] A worker takes several payments at once, up to a configurable limit. It keeps one claim per order and holds no transaction or connection open during payment. All worker tests run at 1 and 8 payments at once.
- [x] Measure orders finished per second for one worker. Set concurrency and replicas so orders finish faster than they arrive at 20 users, with headroom, and count the database connections.
- [x] On shutdown, a worker stops claiming and finishes its current payments, so a deploy leaves no order waiting for a claim to expire.
- [x] Perf: with one API replica, the median p95 of 3 runs at 20 users is no worse than the PR1 median by more than 25% or 15 ms, whichever is larger. The normal replica count is reported separately.

### PR3. Monitoring and alerts
Files: `deploy/chart/` rules and dashboards, `docs/runbooks/`
- [x] One dashboard with traffic, errors, latency, backlog age, database connections and pod count.
- [x] Alerts for error rate, latency, order backlog and crash looping pods. Each links to a runbook with symptoms, checks, mitigation and rollback.
- [x] A SEV1 alert and runbook for overselling or a seat count mismatch, fed by the seat check. An alert and runbook for a node that is not ready.
- [x] Prometheus, Alertmanager, Grafana and Loki run on the `infra` node, with memory limits and 48 hours of retention.
- [x] Unit: `promtool test rules` proves that each alert fires and clears.
- [x] Live: scale the worker to zero. The backlog alert fires within 5 minutes and clears after the worker returns.
- [x] Live: change `reserved` by hand in a test database. The SEV1 alert fires, then clears after the repair.
- [x] Perf: the median p95 of 3 runs at 20 users is no worse than the PR2 median by more than 10% or 10 ms, whichever is larger.
- [x] An alert when monitoring data is missing, above all the seat check. A failed check gives no number, never a zero.
- [x] The seat check reads its numbers in one query. It stays at 0 during a full run at 20 users.
- [x] No alert fires during a normal deploy and a rollback under load.
- [x] Report the time from each fault to its alert, and total cluster memory before and after monitoring.
- [x] The dashboard is a file in the chart. A screenshot is in `docs/images/dashboard.png`.

### PR4. Test users and scaling
Files: `app/checks/capacity.py`, `app/checks/locustfile.py`, `app/checks/autoscale.py`, chart autoscaling
- [x] Locust users browse, buy and poll their order. Load rises until p95 or errors miss the target. Short steps find the edge, and the steps at the edge run for 5 minutes.
- [x] Users wait a random 1 to 3 seconds between actions. Reports give orders per second as well as users.
- [x] Capacity steps start with far more tickets than the run can sell, and fail if any event sells out. Sell-out is a separate test. Latency for 201 and 409 is reported separately, and a 409 never counts as an order.
- [x] Compare one hot event with 100 events at the same load, with Postgres lock waits.
- [x] Record Locust's CPU and free laptop memory. Stop below 2 GB.
- [x] Measure with fixed replicas first. Then add a Horizontal Pod Autoscaler for the API, using metrics-server. Workers use a fixed, measured count, never CPU. The total of all connection pools stays below the Postgres limit, with every pod counted twice for a rollout, plus the migration job, monitoring, and connections reserved for admins.
- [x] Unit: a test checks that connection limit rule against the values files.
- [x] Live: API pods increase under load and return to the minimum afterward. Oversold tickets stay at 0.
- [x] Perf: report the highest passing step before and after autoscaling, and name what limited each run. Fails if autoscaling lowers the passing step.
- [x] Record which alerts fired and whether each was correct.
- [x] Hot event row, in its own PR: the seat update and `COMMIT` go in one message, so sales no longer drop with too many buyers. `make prepare-sale` adds API pods before a planned sale. A limit on waiting requests was not needed.

### PR5. Incident bot and process
Files: `app/src/tickets/incidents.py`, `docs/incident-process.md`, `docs/incidents/TEMPLATE.md`
- [x] The bot receives Alertmanager webhooks. It opens one GitHub issue per incident with severity, start time, dashboard and runbook links. It adds the times and closes the issue when the alert clears. A repeated webhook never opens a second issue.
- [x] An alert that always fires goes to a free check outside the cluster. That check reports when the alert stops arriving, so a dead Prometheus, Alertmanager or `infra` node is noticed. It needs no card and no paid plan.
- [x] Live: stop Prometheus. The outside check reports it. Record how long that took.
- [x] The process page defines severity levels, the steps (detect, acknowledge, mitigate, resolve, review) and who does what. SEV1 is overselling or a full outage. SEV2 is a missed service target. SEV3 has no user impact.
- [x] Unit: webhook tests cover firing, repeat, resolved and GitHub being down.
- [x] Live: scale the worker to zero. One issue opens, then gets the times and closes after recovery.
- [x] Perf: time from alert firing to issue is under 60 seconds.
- [x] Live with the real GitHub: two faults opened one issue each, and both closed.

### PR6. Terraform for k3s on EC2
Files: `infra/`, `Makefile`, CI
- [ ] One stack creates a VPC with a public subnet, one EC2 instance with pinned k3s, ECR, and a GitHub OIDC role limited to this repository. Every resource has a project tag. State stays in a local file that git ignores, so no state bucket outlives a session.
- [ ] Use `m7i-flex.large` (2 vCPU, 8 GB, x86). Before each plan, confirm with `aws ec2 describe-instance-types` that it is still free tier eligible. The fallback is `c7i-flex.large` (4 GB) with Loki and Grafana turned off.
- [ ] Port 80 is open only to your IP address. No other inbound port is open.
- [ ] The instance shuts itself down after 3 hours. Terraform sets its shutdown behaviour to `terminate` and deletes the disk with it, so the limit really deletes it. ECR images stay until `make cloud-down`.
- [ ] `make cloud-plan` reads the plan type and credits with `aws freetier get-account-plan-state` and stops unless the type is `FREE`. It prints the Terraform plan and expected credit use from current prices.
- [ ] Check that ECR, Systems Manager and OIDC work on the Free plan. The AWS pages read so far do not say. If one is blocked, stop and report it.
- [ ] Unit: `terraform fmt`, `validate`, `tflint` and a Trivy configuration scan. These need no AWS account and are the whole of PR6 if the free plan is unavailable.
- [ ] Live, **after your yes**: apply, see the k3s node ready, destroy, then confirm that nothing is left.
- [ ] Perf: record create and destroy times. Fails if destroy needs manual cleanup.

### PR7. Deploy to k3s and scale test
Files: `values-aws.yaml`, `.github/workflows/deploy.yml`, `Makefile`
- [ ] A manually started workflow logs in with OIDC, pushes the image to ECR by commit SHA, runs the Helm upgrade through Systems Manager, then a smoke test. A failed smoke test triggers `helm rollback`.
- [ ] The smoke test runs on the instance through Systems Manager, because port 80 is closed to GitHub runners.
- [ ] k3s exposes the app on port 80 of the instance, with no AWS load balancer. The deploy step refreshes the ECR pull login, which expires after 12 hours.
- [ ] Monitoring is small: one Prometheus with short retention and fixed memory limits.
- [ ] `make cloud-down` empties ECR, destroys the stack, then checks by tag and by direct EC2, EBS, public IP, ECR and IAM role queries that nothing is left.
- [ ] Unit: the rendered AWS chart passes schema validation, and the deploy script's rollback path is tested on kind.
- [ ] Live, **after your yes**: deploy, pass the smoke test, then deploy a broken image and confirm the automatic rollback. In one session, shorten the timer and confirm that the instance and disk are deleted.
- [ ] Perf: run the PR4 steps from this machine. Report the highest passing step, what limited it (one node or the home connection), and credits used.
- [ ] If the apply is skipped, PR7 ships the workflow and the kind rollback test, marked as never run on AWS.

### PR8. Incident drills
Files: `app/checks/faults.py`, `app/checks/drill.py`, `app/checks/drain.py`, `docs/incidents/`
- [x] `make fault NAME=...` starts each drill, and `make fault-clear` always restores the system.

| Drill | Where | Expected response |
| --- | --- | --- |
| Bad release returns errors | Local | `helm rollback` |
| Database connections run out under load | Local | Reduce pods or pool size, then fix the limit |
| Worker stops and orders pile up | Local | Restore the worker, then scale it to clear the backlog |
| A node is lost during a sale | Local | `docker stop` an app worker, never the `infra` node with Prometheus, Alertmanager, the bot and Postgres. Pods restart on the other app worker, then the node returns |

- [x] Each drill gets a report with a timeline, user impact, root cause, time to detect, time to recover, and follow-up issues. At least one follow-up is fixed and the drill is run again.
- [x] Test the disruption budget separately with `kubectl drain` on an app worker during traffic. A stopped node does not use the budget.
- [x] Unit: each fault script can run twice and clear twice safely.
- [x] Live: each drill opens an incident, and a script recovers with commands from the runbook only. A person has not tried it yet.
- [x] Perf: detection within 5 minutes and recovery within 15 minutes. Misses are reported as misses.

### README, last
- [ ] Show the architecture, scaling results, drill results and how to run everything, using the wording in the zero cost rules.
- [ ] Before the repository goes public: run gitleaks over the full history, show you the result, and wait for your OK.

## Cost

Money spent must be $0. The Free plan gives $100 in credits, and up to $100 more for completing activities. AWS states that this plan "ensures you won't incur any charges". When the credits or six months end, the account closes.

Expected credit use is about $0.10 to $0.15 per hour for the instance, disk and public IP address. That is from memory. `make cloud-plan` replaces it with current prices before any apply.

## Verification of the whole project

1. From a clean clone, `make up` and `make test` pass.
2. `make load` prints the highest passing user step and shows 0 oversold tickets.
3. `make fault NAME=bad-release` opens a GitHub issue, and the rollback closes the alert.
4. Stopping a kind worker during a sale opens an incident, and orders recover with 0 oversold.
5. If the free plan is available: `make cloud-plan`, your yes, deploy, load test and `make cloud-down` finish, and the leftover check finds nothing. Otherwise the Terraform checks pass in CI.

## Not proven yet

- The number of users the service can handle. PR4 and PR7 measure it.
- Whether the cluster, monitoring stack and 1,000 Locust users all fit in 15 GB of RAM. If not, the local run stops at a lower step and the report says so.
- Whether you qualify for the AWS Free plan without a card. AWS says most new customers do not need one, but it may ask.
- Whether ECR, Systems Manager and OIDC work on the Free plan.

## Start

The plan is approved. Start PR1 only, after the reboot, when the user says to go.

1. Check that `docker info` and `docker compose version` work without `sudo`.
2. Create the git repository. Set the identity for this repository only: name `Hardik`, email `152079974+ryugA17@users.noreply.github.com`.
3. Save this plan as `docs/plan.md`.
4. Write the order rule tests first and see them fail. Then write the code.
5. When the PR1 checks pass, stop. Show the test output, the 200-buyer result, the killed-worker result and the p95 baseline.
6. Explain in plain words how the order rules prevent overselling, ready for an interview.

Do not start PR2. Creating anything in AWS always waits for a separate yes.
