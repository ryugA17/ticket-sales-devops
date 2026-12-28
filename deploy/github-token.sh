#!/usr/bin/env bash
# Save the GitHub token of the incident bot, without showing it.
#
#   deploy/github-token.sh          ask for the token, test it, save it and give it to the cluster
#   deploy/github-token.sh cluster  give the saved token to the cluster, used by `make up`
set -euo pipefail
umask 077

REPOSITORY=ryugA17/ticket-sales-devops
FILE=${XDG_CONFIG_HOME:-$HOME/.config}/ticket-sales/github-token

if [[ ${1:-} != cluster ]]; then
  read -rsp "Paste the token, then press Enter. It is not shown: " TOKEN
  echo
  # Through stdin, because other users can read command arguments.
  STATUS=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 -K - \
    "https://api.github.com/repos/$REPOSITORY/issues?per_page=1" \
    <<<"header = \"Authorization: Bearer $TOKEN\"")
  if [[ $STATUS != 200 ]]; then
    echo "GitHub answered $STATUS, so the token was not saved. It needs access to the issues of $REPOSITORY." >&2
    exit 1
  fi
  mkdir -p "$(dirname "$FILE")"
  printf '%s\n' "$TOKEN" >"$FILE"
  chmod 600 "$FILE"
  echo "Saved. The token can read issues. Writing is tested by the first issue."
fi

if [[ -s $FILE ]] && kubectl --context kind-tickets get namespace default >/dev/null 2>&1; then
  kubectl --context kind-tickets create secret generic github-token --from-file=token=/dev/stdin --dry-run=client -o yaml \
    <"$FILE" | kubectl --context kind-tickets apply --server-side --force-conflicts -f - >/dev/null
  echo "The incident bot has the token. It can take a minute to reach the pod."
fi
