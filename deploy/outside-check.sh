#!/usr/bin/env bash
# The check outside the cluster, as a systemd service of this user.
#
#   deploy/outside-check.sh start|stop
#
# It opens an issue when the cluster's monitoring stops. It cannot notice that this laptop is off.
set -euo pipefail
cd "$(dirname "$0")/.."

UNIT=ticket-sales-outside-check.service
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
Environment=GITHUB_TOKEN_FILE=%E/ticket-sales/github-token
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
*)
  echo "usage: $0 start|stop" >&2
  exit 1
  ;;
esac
