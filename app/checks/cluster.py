"""The app running on the local kind cluster, with the same interface as stack.Stack."""

import json
import subprocess

from stack import ROOT

CONTEXT = "kind-tickets"


class Cluster:
    url = "http://127.0.0.1:8080"

    def kubectl(self, *args: str, stdin: str | None = None) -> str:
        return subprocess.run(
            ["kubectl", "--context", CONTEXT, *args],
            check=True, text=True, stdout=subprocess.PIPE, input=stdin,
        ).stdout  # fmt: skip

    def helm(self, *args: str) -> str:
        return subprocess.run(
            ["helm", "--kube-context", CONTEXT, *args],
            check=True, text=True, stdout=subprocess.PIPE, cwd=ROOT,
        ).stdout  # fmt: skip

    def configure(self, *settings: str, timeout: str = "3m") -> None:
        """Change chart values, keep the rest, and wait for the rollout."""
        flags = [flag for setting in settings for flag in ("--set", setting)]
        self.helm(
            "upgrade", "tickets", "deploy/chart", "--reuse-values", *flags,
            "--wait", "--wait-for-jobs", "--timeout", timeout,
        )  # fmt: skip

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
        """No monitoring container may have restarted or run out of memory."""
        pods = json.loads(self.kubectl("get", "pods", "-n", "monitoring", "-o", "json"))["items"]
        containers = [
            (pod["metadata"]["name"], status)
            for pod in pods
            for status in pod["status"]["containerStatuses"]
        ]
        restarted = [
            f"{pod}/{s['name']}: {s['restartCount']} restarts, last {s['lastState']}"
            for pod, s in containers
            if s["restartCount"] or s["lastState"]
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
