"""Start one fault for a drill, or put everything back. Both are safe to repeat.

uv run python checks/faults.py start bad-release|connections|worker-stop|node-lost
uv run python checks/faults.py clear
"""

import json
import subprocess
import sys

from cluster import Cluster, load_image

NOTE = "TEST, never roll back to this: a fault for a drill"
BAD_TAG = "release-2027-01"
# A column that does not exist. The health checks do not write an order, so they pass.
BAD_RELEASE = """
FROM tickets:{tag}
USER 0
RUN sed -i 's/INSERT INTO orders (event_id, user_id, idempotency_key/\
INSERT INTO orders (event_id, buyer_id, idempotency_key/' \
/app/.venv/lib/python3.14/site-packages/tickets/orders.py \
&& grep -q buyer_id /app/.venv/lib/python3.14/site-packages/tickets/orders.py
USER 10001
"""


def docker(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(
        ["docker", *args], check=True, text=True, stdout=subprocess.PIPE, input=stdin
    ).stdout


def bad_release(cluster: Cluster) -> None:
    tag = cluster.values("image")["tag"]
    if tag != BAD_TAG:
        docker(
            "build",
            "--quiet",
            "--tag",
            f"tickets:{BAD_TAG}",
            "-",
            stdin=BAD_RELEASE.format(tag=tag),
        )
        load_image(BAD_TAG)
        cluster.configure(f"image.tag={BAD_TAG}", note=NOTE)


def connections(cluster: Cluster) -> None:
    """A well meant change before a big sale: more pods with bigger pools."""
    cluster.configure("api.poolSize=40", "api.autoscaling.minReplicas=6", note=NOTE)


def worker_stop(cluster: Cluster) -> None:
    cluster.kubectl("scale", "deploy/worker", "--replicas=0")


def app_nodes(cluster: Cluster) -> list[str]:
    """Never the infra node, which runs Postgres, Prometheus and the incident bot."""
    out = cluster.kubectl("get", "nodes", "-l", "tickets/role=app", "-o", "name")
    return sorted(line.removeprefix("node/") for line in out.split())


def pods_of(cluster: Cluster, component: str) -> list[dict]:
    selector = f"app.kubernetes.io/component={component}"
    pods = json.loads(cluster.kubectl("get", "pods", "-l", selector, "-o", "json"))["items"]
    return [pod for pod in pods if "deletionTimestamp" not in pod["metadata"]]


def nodes_of(cluster: Cluster, component: str) -> list[str]:
    return [pod["spec"]["nodeName"] for pod in pods_of(cluster, component)]


def spread(cluster: Cluster) -> None:
    """Pods stay where they are when a node returns, so all of them can sit on one node."""
    cluster.kubectl("rollout", "restart", "deploy/api", "deploy/worker")
    for workload in ("deploy/api", "deploy/worker"):
        cluster.kubectl("rollout", "status", workload, "--timeout=180s")


def running(node: str) -> bool:
    return docker("inspect", "-f", "{{.State.Running}}", node).strip() == "true"


def node_lost(cluster: Cluster) -> None:
    nodes = app_nodes(cluster)
    if all(map(running, nodes)):
        docker("stop", nodes[0])


FAULTS = {
    "bad-release": bad_release,
    "connections": connections,
    "worker-stop": worker_stop,
    "node-lost": node_lost,
}


def history(cluster: Cluster) -> list[dict]:
    return json.loads(cluster.helm("history", "tickets", "-o", "json"))


def start(cluster: Cluster, name: str) -> None:
    FAULTS[name](cluster)


def is_normal(cluster: Cluster) -> bool:
    workers = cluster.kubectl("get", "deploy/worker", "-o", "jsonpath={.spec.replicas}")
    return (
        history(cluster)[-1]["status"] == "deployed"
        and history(cluster)[-1]["description"] != NOTE
        and int(workers) == cluster.values("worker")["replicas"]
        and all(map(running, app_nodes(cluster)))
    )


def clear(cluster: Cluster) -> None:
    """Also after a drill that was repaired by hand, or stopped halfway."""
    for node in app_nodes(cluster):
        docker("start", node)
        cluster.kubectl("uncordon", node)
    cluster.kubectl("wait", "--for=condition=Ready", "nodes", "--all", "--timeout=180s")
    # Only a release of a drill, or one that failed, is undone. A newer good one stays.
    *older, newest = history(cluster)
    if newest["description"] == NOTE or newest["status"] == "failed":
        good = [
            str(r["revision"])
            for r in older
            if r["description"] != NOTE and r["status"] in ("superseded", "deployed")
        ]
        wait = ["--wait", "--wait-for-jobs", "--timeout", "3m"]
        cluster.helm("rollback", "tickets", good[-1], *wait)
    # `kubectl scale` changes the count behind Helm's back.
    replicas = cluster.values("worker")["replicas"]
    cluster.kubectl("scale", "deploy/worker", f"--replicas={replicas}")
    for workload in ("deploy/worker", "deploy/api"):
        cluster.kubectl("rollout", "status", workload, "--timeout=180s")
    if set(nodes_of(cluster, "api")) != set(app_nodes(cluster)):
        spread(cluster)


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["start", name] if name in FAULTS:
            start(Cluster(), name)
            print(f"Started: {name}. Undo it with `make fault-clear`.")
        case ["clear"]:
            clear(Cluster())
            print("Everything is back to normal.")
        case _:
            sys.exit(f"usage: make fault NAME={'|'.join(FAULTS)}, or make fault-clear")
