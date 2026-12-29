"""Start one fault for a drill, or put everything back. Both are safe to repeat.

uv run python checks/faults.py start bad-release|connections|worker-stop|node-lost
uv run python checks/faults.py clear
uv run python checks/faults.py can-go-back   may Helm undo a failed deploy? For deploy/up.sh
uv run python checks/faults.py unlock   after a Helm that was killed halfway, for deploy/up.sh
"""

import json
import subprocess
import sys

from cluster import Cluster, load_image

NOTE = "TEST, never roll back to this: a fault for a drill"
BAD_TAG = "release-2027-01"
BAD_POOL = 40
WORKED = ("superseded", "deployed")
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
    if cluster.values("api")["poolSize"] != BAD_POOL:
        # Someone in a hurry, without the test orders that a deploy places.
        settings = [f"api.poolSize={BAD_POOL}", "api.autoscaling.minReplicas=6"]
        cluster.configure(*settings, note=NOTE, safe=False)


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
    """A pod that still waits for a node has none."""
    pods = pods_of(cluster, component)
    return [pod["spec"]["nodeName"] for pod in pods if "nodeName" in pod["spec"]]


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


class NoGoodRelease(RuntimeError):
    pass


def history(cluster: Cluster) -> list[dict]:
    return json.loads(cluster.helm("history", "tickets", "-o", "json"))


def start(cluster: Cluster, name: str) -> None:
    FAULTS[name](cluster)


def is_fault(values: dict) -> bool:
    """Judged by content. A later change, such as `make end-sale`, keeps the bad values."""
    return values["image"]["tag"] == BAD_TAG or values["api"]["poolSize"] == BAD_POOL


def last_good(cluster: Cluster) -> str:
    """The newest release that worked, has no fault and sends incidents to the same GitHub.

    After a check that was killed, the newest one names a fake GitHub. Then any real one is good.
    """
    repository = cluster.values("incidentBot")["repository"]
    real = None
    for release in reversed(history(cluster)):
        if release["status"] in WORKED:
            values = cluster.all_values(release["revision"])
            if is_fault(values):
                continue
            its_repository = values["incidentBot"]["repository"]
            if its_repository == repository:
                return str(release["revision"])
            if not its_repository.startswith("check/"):
                real = real or str(release["revision"])
    if real:
        return real
    raise NoGoodRelease("Helm has no good release left to go back to. Run `make up`.")


def can_go_back(cluster: Cluster) -> bool:
    """`helm --rollback-on-failure` takes the newest release that worked, whatever is in it."""
    for release in reversed(history(cluster)):
        if release["status"] in WORKED:
            values = cluster.all_values(release["revision"])
            return not is_fault(values) and not values["incidentBot"]["repository"].startswith(
                "check/"
            )
    return False


def roll_back(cluster: Cluster, *flags: str) -> None:
    if history(cluster)[-1]["status"].startswith("pending"):
        # The same status as a Helm that was killed.
        busy = subprocess.run(["pgrep", "-x", "helm"], stdout=subprocess.DEVNULL, check=False)
        if busy.returncode == 0:
            raise RuntimeError("Another Helm command is running. Wait for it, then try again.")
    cluster.helm("rollback", "tickets", last_good(cluster), "--timeout", "3m", *flags)


def is_normal(cluster: Cluster) -> bool:
    workers = cluster.kubectl("get", "deploy/worker", "-o", "jsonpath={.spec.replicas}")
    values = cluster.all_values()
    return (
        history(cluster)[-1]["status"] == "deployed"
        and not is_fault(values)
        and int(workers) == values["worker"]["replicas"]
        and all(map(running, app_nodes(cluster)))
    )


def clear(cluster: Cluster) -> None:
    """Also after a drill that was repaired by hand, or stopped halfway."""
    for node in app_nodes(cluster):
        docker("start", node)
        cluster.kubectl("uncordon", node)
    cluster.kubectl("wait", "--for=condition=Ready", "nodes", "--all", "--timeout=180s")
    # A newer release without a fault stays.
    if history(cluster)[-1]["status"] != "deployed" or is_fault(cluster.all_values()):
        roll_back(cluster, "--wait", "--wait-for-jobs")
    # `kubectl scale` changes the count behind Helm's back.
    replicas = cluster.values("worker")["replicas"]
    cluster.kubectl("scale", "deploy/worker", f"--replicas={replicas}")
    for workload in ("deploy/worker", "deploy/api"):
        cluster.kubectl("rollout", "status", workload, "--timeout=180s")
    if set(nodes_of(cluster, "api")) != set(app_nodes(cluster)):
        spread(cluster)


def main(*arguments: str) -> None:
    match arguments:
        case ["start", name] if name in FAULTS:
            try:
                start(Cluster(), name)
            except subprocess.CalledProcessError as error:
                if name != "bad-release" or error.cmd[0] != "helm":
                    raise
                sys.exit("The test orders failed, and Helm brought the last release back.")
            print(f"Started: {name}. Undo it with `make fault-clear`.")
        case ["clear"]:
            clear(cluster := Cluster())
            if cluster.values("incidentBot")["repository"].startswith("check/"):
                sys.exit("The incident bot still uses a fake GitHub. Run `make up`.")
            print("Everything is back to normal.")
        case ["can-go-back"]:
            print("yes" if can_go_back(Cluster()) else "no")
        case ["unlock"]:
            # `make up` installs the new code next and waits for that, so any older release will do.
            try:
                roll_back(cluster := Cluster())
            except NoGoodRelease:
                cluster.helm("rollback", "tickets", "--timeout", "3m")
        case _:
            sys.exit(f"usage: make fault NAME={'|'.join(FAULTS)}, or make fault-clear")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except RuntimeError as error:
        sys.exit(str(error))
