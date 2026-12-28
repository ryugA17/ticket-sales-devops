# GitHubTokenRejected

**SEV2.** GitHub refuses the token of the incident bot. It has expired, was revoked, or has no access to the issues of this repository. Alerts still fire, but no issue opens. Nothing is lost, because the bot keeps the incidents. Buyers notice nothing.

This alert cannot open its own issue until the token works again. It shows on the dashboard, and the outside check shows a desktop notification.

## Check

1. `kubectl logs deploy/incident-bot --tail=20` shows the answer. 401 is an expired or revoked token. 403 or 404 is a token without access, or one that can only read issues.
2. Until this is fixed, watch the *Alerts* panel of the dashboard for other incidents.

## Mitigate

1. Create a new token as described in the [incident process](../incident-process.md#set-up).
2. Run `make github-token`. The bot and the outside check read the new token without a restart, within a few minutes.
3. The waiting incidents become issues. This one opens and closes as well.

## Roll back

There is nothing to roll back. An old token that was revoked cannot be used again.
