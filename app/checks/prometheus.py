"""Ask the cluster's Prometheus and Alertmanager questions through port-forwards."""

import subprocess
import time
from contextlib import contextmanager

import httpx
from cluster import CONTEXT


@contextmanager
def forward(target: str, local: int, remote: int, namespace: str = "monitoring"):
    process = subprocess.Popen(
        ["kubectl", "--context", CONTEXT, "port-forward", "-n", namespace, target,
         f"{local}:{remote}"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )  # fmt: skip
    try:
        assert "Forwarding" in process.stdout.readline(), f"cannot reach {target}"
        yield f"http://127.0.0.1:{local}"
    finally:
        process.kill()
        process.wait()


class Prometheus:
    def __init__(self, url: str):
        self._client = httpx.Client(base_url=url, timeout=20)

    def query(self, promql: str, at: float | None = None) -> list[tuple[dict, float]]:
        params = {"query": promql} | ({"time": at} if at else {})
        reply = self._client.get("/api/v1/query", params=params).raise_for_status().json()
        return [(r["metric"], float(r["value"][1])) for r in reply["data"]["result"]]

    def number(self, promql: str) -> float | None:
        result = self.query(promql)
        return result[0][1] if result else None

    def firing(self) -> set[str]:
        return {
            m["alertname"] for m, _ in self.query('ALERTS{alertstate="firing", severity!="none"}')
        }

    def alerts_since(self, started: float, state: str) -> dict[str, int]:
        """Alerts seen in this state since a moment, with the number of samples."""
        window = f"{int(time.time() - started) + 1}s"
        found = self.query(
            "sum by (alertname) (count_over_time("
            f'ALERTS{{alertstate="{state}", severity!="none"}}[{window}]))'
        )
        return {m["alertname"]: int(n) for m, n in found}


@contextmanager
def prometheus():
    with forward("service/prometheus-operated", 19090, 9090) as url:
        yield Prometheus(url)
