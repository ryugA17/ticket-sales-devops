"""The outside check as a real service on this laptop, with a fake GitHub.

- GitHub rejects the token: an alert fires and a desktop notification appears.
- `make pause` and `make resume` stop and start the whole cluster without an issue.
"""

import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from cluster import Cluster
from fake_bot import TOKEN, fake_github, refuse_outside_check
from prometheus import prometheus
from stack import ROOT

SCRIPT = ROOT / "deploy" / "outside-check.sh"
UNIT = "ticket-sales-outside-check"
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
UNIT_FILE = CONFIG / "systemd" / "user" / f"{UNIT}.service"
cluster = Cluster()


def script(command: str, **env: str) -> None:
    subprocess.run([SCRIPT, command], check=True, env=os.environ | env)


def active() -> bool:
    command = ["systemctl", "--user", "is-active", "--quiet", UNIT]
    return subprocess.run(command, check=False).returncode == 0


def wait(what: str, condition: Callable[[], object], limit: float = 420) -> float:
    began = time.monotonic()
    while not condition():
        assert time.monotonic() - began < limit, f"not in time: {what}"
        time.sleep(1)
    return time.monotonic() - began


def rejected_token(github) -> None:
    print("== GitHub rejects the token")
    with tempfile.TemporaryFile("w+") as seen:
        rule = "interface='org.freedesktop.Notifications',member='Notify'"
        watching = subprocess.Popen(["dbus-monitor", "--session", rule], stdout=seen)

        def notified() -> bool:
            seen.seek(0)
            return "GitHub rejects the incident token" in seen.read()

        try:
            github.fail_with = 401
            with prometheus() as prom:
                began = time.monotonic()
                wait("a desktop notification", notified)
                shown = time.monotonic() - began
                wait("GitHubTokenRejected", lambda: "GitHubTokenRejected" in prom.firing())
                fired = time.monotonic() - began
                print(f"   notification after {shown:.0f} s, alert after {fired:.0f} s")
                assert not github.issues
                github.fail_with = None
                cleared = wait("the alert clears", lambda: not prom.firing())
                closed = wait(
                    "its issue", lambda: [i["state"] for i in github.issues] == ["closed"]
                )
                print(f"   new token: cleared after {cleared:.0f} s, issue {closed:.0f} s later")
        finally:
            github.fail_with = None
            watching.terminate()


def pause_and_resume(github) -> None:
    print("== the cluster stops on purpose")
    before = len(github.issues)
    script("pause")
    assert not active()
    time.sleep(240)  # the check would report after 3 minutes
    assert len(github.issues) == before, "an issue during the pause"
    began = time.monotonic()
    script("resume")
    assert active()
    print(f"   paused for 4 minutes, back after {time.monotonic() - began:.0f} s")
    time.sleep(240)
    new = github.issues[before:]
    print("   issues from the outside check:", sum("MonitoringDown" in i["title"] for i in new))
    print("   issues from the bot after the start:", [i["title"] for i in new] or "none")
    assert not new


refuse_outside_check()
if UNIT_FILE.exists():
    sys.exit("Your own outside check is paused. Run `make outside-check-stop` first.")
with fake_github(cluster) as (github, repository), tempfile.NamedTemporaryFile("w") as token:
    token.write(TOKEN)
    token.flush()
    try:
        script("start", GITHUB_API=github.url, GITHUB_REPOSITORY=repository,
               GITHUB_TOKEN_FILE=token.name)  # fmt: skip
        time.sleep(200)
        assert not github.issues, "an issue on a healthy cluster"
        if "--pause" not in sys.argv:
            rejected_token(github)
        pause_and_resume(github)
    finally:
        try:
            script("resume")
        finally:
            script("stop")
            state = Path.home() / ".local/state/ticket-sales"
            for file in state.glob(f"outside-check-{repository.replace('/', '_')}.db*"):
                file.unlink()
cluster.check_seats()
print("PASS")
