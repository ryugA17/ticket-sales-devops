"""Drain an app node that holds every API pod, while users buy tickets with retries off.

The disruption budget must make the drain wait: one API pod stays ready the whole time.
"""

import subprocess

import faults
from cluster import CONTEXT, Cluster
from fake_bot import clean_up_when_stopped, finish_cleanup
from traffic import Traffic
from watching import watching

cluster = Cluster()


def ready_pods() -> int:
    return int(cluster.kubectl("get", "deploy/api", "-o", "jsonpath={.status.readyReplicas}") or 0)


clean_up_when_stopped()
node, other = faults.app_nodes(cluster)
try:
    # Put every API pod on one node, or the budget has nothing to hold back.
    cluster.kubectl("cordon", other)
    cluster.kubectl("rollout", "restart", "deploy/api")
    cluster.kubectl("rollout", "status", "deploy/api", "--timeout=180s")
    cluster.kubectl("uncordon", other)
    assert set(faults.nodes_of(cluster, "api")) == {node}, faults.nodes_of(cluster, "api")
    with Traffic(cluster.new_event(10_000_000)) as traffic, watching(ready_pods, 0.5) as ready:
        drained = subprocess.run(
            ["kubectl", "--context", CONTEXT, "drain", node, "--ignore-daemonsets",
             "--delete-emptydir-data", "--timeout=180s"],
            text=True, capture_output=True,
        )  # fmt: skip
        cluster.kubectl("rollout", "status", "deploy/api", "--timeout=180s")
    assert drained.returncode == 0, drained.stderr
    assert node not in faults.nodes_of(cluster, "api") + faults.nodes_of(cluster, "worker")
finally:
    finish_cleanup()
    faults.clear(cluster)
held = sum(
    'pods/"api-' in line and "disruption budget" in line for line in drained.stderr.splitlines()
)
print(f"API evictions the budget held back: {held}, fewest ready API pods: {min(ready)}")
print(f"first tries: {dict(traffic.first_try)}, after one retry: {dict(traffic.final)}")
cluster.check_seats()
assert held, "the budget was never needed, so this proved nothing"
assert min(ready) >= 1
assert set(traffic.first_try) == {201}
print("PASS")
