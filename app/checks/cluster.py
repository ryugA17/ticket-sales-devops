"""The app running on the local kind cluster, with the same interface as stack.Stack."""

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


def load_image(tag: str) -> None:
    subprocess.run(
        ["kind", "load", "docker-image", f"tickets:{tag}", "--name", "tickets"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
