#!/usr/bin/env bash
# The check outside the cluster, as a systemd service of this user.
#
#   deploy/outside-check.sh start|stop
#   deploy/outside-check.sh pause    stop the check, then the cluster. Its data stays
#   deploy/outside-check.sh resume   start the cluster, wait for its heartbeat, then start the check
#
# It opens an issue when the cluster's monitoring stops. It cannot notice that this laptop is off.
set -euo pipefail
cd "$(dirname "$0")/.."

UNIT=ticket-sales-outside-check.service
HEARTBEAT=/api/v1/namespaces/default/services/incident-bot:http/proxy/heartbeat
nodes() { docker ps -a --filter label=io.x-k8s.kind.cluster=tickets --format '{{.Names}}' | sort; }
fresh_heartbeat() {
  local at
  at=$(kubectl --context kind-tickets get --raw "$HEARTBEAT" 2>/dev/null) || return 1
  # Bash would run a command inside this text, so it must be a number.
  [[ $at =~ ^[0-9]+$ ]] && ((at > $(date +%s) - 120))
}
FOLDER=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user

case ${1:-} in
start)
  (cd app && uv sync --quiet)
  mkdir -p "$FOLDER"
  cat >"$FOLDER/$UNIT" <<UNIT
[Unit]
Description=Reports when the monitoring of the ticket sales cluster stops

[Service]
ExecStart="$PWD/app/.venv/bin/tickets" outside-check
Environment="PATH=$PATH"
${KUBECONFIG:+Environment="KUBECONFIG=$KUBECONFIG"}
Environment=DATA_DIR=%h/.local/state/ticket-sales
Environment=GITHUB_REPOSITORY=${GITHUB_REPOSITORY:-ryugA17/ticket-sales-devops}
Environment=GITHUB_TOKEN_FILE=${GITHUB_TOKEN_FILE:-%E/ticket-sales/github-token}
Environment=GITHUB_API=${GITHUB_API:-https://api.github.com}
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
UNIT
  systemctl --user daemon-reload
  systemctl --user enable --quiet "$UNIT"
  systemctl --user restart "$UNIT"
  echo "Running. Logs: journalctl --user -u $UNIT"
  ;;
stop)
  systemctl --user disable --now --quiet "$UNIT" 2>/dev/null || true
  rm -f "$FOLDER/$UNIT"
  ;;
pause)
  # Disabled, so that a login or a restart of the laptop does not start it again.
  if [[ -f $FOLDER/$UNIT ]]; then systemctl --user disable --now --quiet "$UNIT"; fi
  nodes | xargs -r docker stop -t 60 >/dev/null
  echo "The outside check and the cluster are stopped. Continue with: make resume"
  ;;
resume)
  nodes | xargs -r docker start >/dev/null  # sorted, so the control plane is first
  echo "Waiting for the heartbeat of the cluster, up to 10 minutes"
  END=$((SECONDS + 600))
  until fresh_heartbeat || ((SECONDS > END)); do sleep 5; done
  if [[ -f $FOLDER/$UNIT ]]; then
    systemctl --user enable --now --quiet "$UNIT"
    echo "The outside check runs again."
  fi
  if ! fresh_heartbeat; then
    echo "No heartbeat yet. See docs/runbooks/MonitoringDown.md" >&2
    exit 1
  fi
  ;;
*)
  echo "usage: $0 start|stop|pause|resume" >&2
  exit 1
  ;;
esac
