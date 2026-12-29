# Incident process

## Severity

| Level | Meaning | Examples | Start work |
| --- | --- | --- | --- |
| SEV1 | Overselling or a full outage | SeatCountMismatch, ApiDown | At once |
| SEV2 | A service target is missed, or an outage would go unnoticed | HighLatency, OrderBacklog, MonitoringDown | Within 15 minutes |
| SEV3 | No effect on buyers | PodCrashLooping, NodeNotReady | The next working day |

## Steps

One person runs this project, so the same person does every step. In a team, the incident lead decides and writes, and others investigate.

1. **Detect.** An alert opens a GitHub issue with the label `incident`. The issue has the severity, the start time, the runbook and the dashboard.
2. **Acknowledge.** Assign the issue to yourself. That tells others that someone works on it.
3. **Mitigate.** Follow the runbook. Help buyers first and look for the cause later. A rollback is often the fastest way.
4. **Resolve.** When the alert clears, the bot adds the times and closes the issue. Check that buyers can order again.
5. **Review.** For SEV1 and SEV2, copy the [template](incidents/TEMPLATE.md) within two days. Each follow-up gets its own issue.

Write notes as comments. The bot replaces the text of the issue.

## From alert to issue

```
Prometheus -> Alertmanager -> incident bot -> GitHub issue
                                   ^
                    outside check on the laptop -> GitHub issue
```

- **One issue for each incident.** An incident is one kind of alert, from its start until every alert of that kind has cleared. Repeated alerts update the issue. If the alert comes back later, that is a new incident. An alert that is away for less than a minute has not cleared.
- **One fault can raise two kinds of alert.** They get two issues. The exception is MonitoringDataMissing for the API or the workers. It is held back while ApiDown or OrderBacklog explains it.
- **Prometheus decides when an incident is over.** The bot asks it every 15 seconds. While Prometheus is down, incidents stay open. A message from Alertmanager is not enough, because Alertmanager also reports the end of an alert when Prometheus stops.
- **If GitHub is down**, the bot keeps the incidents in a file on its own volume and tries again, at least once a minute. An issue is also written for an incident that is already over.
- **If the bot is down**, Alertmanager tries again. It gives up on an alert that ends before it was delivered, so the bot also reads the history of Prometheus when it starts and every 15 seconds. Prometheus keeps 2 days, and the bot reads at most one.
- **If Prometheus, Alertmanager, the bot or the cluster is down**, the outside check opens the issue MonitoringDown after about 3 minutes.

## What this cannot detect

- **The laptop being off or asleep.** The cluster and the outside check both run on it, so nothing is left to send an alert. An outside service would be needed for that.
- **GitHub being down for good.** The incidents wait, and only the log of the bot shows it.
- **An alert that starts and ends while the volume of the bot is lost.**

## When the token stops working

Fine-grained tokens have an end date. The bot and the outside check each test the token every 5 minutes, also when there is no incident. If GitHub rejects it, the alert [GitHubTokenRejected](runbooks/GitHubTokenRejected.md) fires, and the laptop shows a desktop notification. The incidents wait for the new token.

## Stopping the cluster on purpose

Run `make pause`. It stops the outside check first and then the cluster, and it keeps the data. The check also stays off after a restart of the laptop. Run `make resume` to start the cluster. The check starts again once the heartbeat is back. If you stop the cluster or Docker in another way, the check opens an issue after about 3 minutes, as it should.

If you delete an issue on GitHub, the bot leaves it deleted.

## Tests

The checks that cause faults or an overload, such as `make alerts` and `make capacity`, send the bot to a fake GitHub while they run. They open no real issue. If one is killed, run `make up`. `make incidents` refuses to start while the outside check runs. Other tests that stop part of the system for longer, such as a drill, do open issues.

## After a deploy

Each deploy places 5 test orders. If they fail, `make up` ends with an error, prints the log of the job, and Helm brings the last release back. `helm history tickets` then shows *Rollback* in the newest line. The alert HighErrorRate can still open an issue for the errors in between.

## Drills

A drill causes a real fault during sales and is repaired with the runbook only. The reports are in [incidents](incidents).

- `make drill NAME=bad-release` runs a whole drill and prints the times. The other names are `connections`, `worker-stop` and `node-lost`. It opens a real issue. Add `ARGS=--fake` for a rehearsal with a fake GitHub.
- `make fault NAME=worker-stop` only starts the fault, so that you can repair it by hand. It also opens a real issue.
- `make fault-clear` puts everything back, also after a drill that stopped halfway.
- `make drain` empties an app node during sales, to test the disruption budget. It opens no issue.

## Set up

1. Create a token on GitHub: your picture, *Settings*, *Developer settings*, *Personal access tokens*, *Fine-grained tokens*, *Generate new token*.
   - *Expiration*: 30 days.
   - *Repository access*: *Only select repositories*, then only `ticket-sales-devops`.
   - *Permissions*, *Repository permissions*: *Issues*, *Read and write*. GitHub adds *Metadata*, *Read-only* by itself. Choose nothing else.
2. Run `make github-token` in your own terminal and paste the token. It is not shown. It is saved in `~/.config/ticket-sales/github-token`, which only you can read, and in a Secret in the local cluster. It is never in this repository, in a log or in a command argument.
3. Run `make outside-check` to start the check on the laptop. It starts again after a login. `make down` stops it.

To remove the token, delete it on GitHub, then run `rm ~/.config/ticket-sales/github-token` and `kubectl delete secret github-token`.
