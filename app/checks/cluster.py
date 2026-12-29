"""The app running on the local kind cluster, with the same interface as stack.Stack."""

import json
import signal
import subprocess
import sys
from datetime import UTC, datetime

from stack import ROOT

CONTEXT = "kind-tickets"


def require_local_kind() -> None:
    """Stop unless the context leads to the kind cluster in Docker on this machine.

    The name of a context proves nothing, so this compares the address in it with the port
    that Docker publishes for the kind node.
    """

    def output(*command: str) -> str:
        return subprocess.run(command, text=True, capture_output=True).stdout.strip()

    server = output(
        "kubectl", "config", "view", "--minify", "--context", CONTEXT,
        "-o", "jsonpath={.clusters[0].cluster.server}",
    )  # fmt: skip
    published = output("docker", "port", "tickets-control-plane", "6443/tcp").splitlines()
    if server not in [f"https://{address}" for address in published]:
        sys.exit(
            f"Refused: these checks change and empty the database. {CONTEXT} points to"
            f" {server or 'nothing'}, but the local kind cluster is at {published or 'no address'}."
        )


BEGAN = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")  # like the times of Kubernetes


class Cluster:
    """Can only be created for the local kind cluster."""

    url = "http://127.0.0.1:8080"

    def __init__(self):
        require_local_kind()

    def empty_database(self) -> None:
        """The only way a check may delete all events and orders."""
        require_local_kind()
        self.query("TRUNCATE events, orders, payments CASCADE")

    def kubectl(self, *args: str, stdin: str | None = None) -> str:
        return subprocess.run(
            ["kubectl", "--context", CONTEXT, *args],
            check=True, text=True, stdout=subprocess.PIPE, input=stdin,
        ).stdout  # fmt: skip

    def helm(self, *args: str) -> str:
        # A signal waits until Helm is done. Helm stopped halfway leaves the release locked.
        # The terminal signals its whole session, so Helm gets its own.
        signals = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
        before = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
        try:
            return subprocess.run(
                ["helm", "--kube-context", CONTEXT, *args],
                check=True, text=True, stdout=subprocess.PIPE, cwd=ROOT, start_new_session=True,
            ).stdout  # fmt: skip
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, before)

    def configure(
        self, *settings: str, timeout: str = "3m", note: str = "", safe: bool = True
    ) -> None:
        """Change chart values, keep the rest, and wait for the rollout.

        A safe change places test orders at the end, and Helm rolls it back if they fail. Do not
        use it to clean up, or a failure brings back what should go away.
        """
        flags = [flag for setting in settings for flag in ("--set", setting)]
        self.helm(
            "upgrade", "tickets", "deploy/chart", "--reuse-values", *flags,
            *(["--description", note] if note else []),
            "--rollback-on-failure" if safe else "--no-hooks",
            "--wait", "--wait-for-jobs", "--timeout", timeout,
        )  # fmt: skip

    def all_values(self, revision: int = 0) -> dict:
        """The chart values of a release. Without a number, of the newest."""
        which = ["--revision", str(revision)] if revision else []
        return json.loads(self.helm("get", "values", "tickets", "--all", "-o", "json", *which))

    def values(self, part: str) -> dict:
        """The chart values in use for one part of the app."""
        return self.all_values()[part]

    def query(self, sql: str) -> list[tuple[str, ...]]:
        """Rows as text, because they come from psql."""
        psql = ["psql", "-U", "tickets", "-v", "ON_ERROR_STOP=1", "-qAt", "-F", "\t"]
        out = self.kubectl("exec", "-i", "postgres-0", "--", *psql, stdin=sql)
        return [tuple(line.split("\t")) for line in out.splitlines()]

    def new_event(self, capacity: int) -> int:
        out = self.kubectl("exec", "deploy/api", "-c", "api", "--",
                           "tickets", "seed", "--capacity", str(capacity))  # fmt: skip
        return int(out)

    def check_seats(self) -> None:
        print(
            self.kubectl("exec", "deploy/api", "-c", "api", "--", "tickets", "check-seats"), end=""
        )

    def check_monitoring_pods(self) -> None:
        """No monitoring container may have restarted since this check began, or run out of memory.

        Earlier restarts do not count, because `make pause` and `make resume` cause them.
        """
        pods = json.loads(self.kubectl("get", "pods", "-n", "monitoring", "-o", "json"))["items"]
        containers = [
            (pod["metadata"]["name"], status)
            for pod in pods
            for status in pod["status"]["containerStatuses"]
        ]
        restarted = [
            f"{pod}/{s['name']}: {s['restartCount']} restarts, last {s['lastState']}"
            for pod, s in containers
            if s["lastState"] and (s["lastState"]["terminated"]["finishedAt"] or "") >= BEGAN
        ]
        # The kernel's counters. They also see a killed child process that restarts no container.
        read = "find /sys/fs/cgroup -path '*-pod*.slice/memory.events' | xargs grep -h '^oom_kill '"
        counters = subprocess.run(
            ["docker", "exec", "tickets-worker", "sh", "-c", read],
            check=True, text=True, stdout=subprocess.PIPE,
        ).stdout.split()[1::2]  # fmt: skip
        assert counters
        killed = sum(map(int, counters))
        print(
            f"monitoring containers {len(containers)}, restarted: {restarted or 'none'},"
            f" out-of-memory kills in the pods of the infra node: {killed}"
        )
        assert not restarted
        assert not killed


def load_image(tag: str) -> None:
    subprocess.run(
        ["kind", "load", "docker-image", f"tickets:{tag}", "--name", "tickets"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
