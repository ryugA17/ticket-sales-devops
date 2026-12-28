"""Jump from no load to 4,000 users.

Without options, API pods must grow from the minimum and return to it afterwards. With
--prepared, `make prepare-sale` runs first, and then every target must be met from the start.
`make end-sale` then always runs, also when the load test fails or is stopped.
"""

import json
import signal
import subprocess
import sys
import threading
import time

from capacity import cluster, load_test, step
from stack import ROOT

USERS, SECONDS, SHRINK_LIMIT = 4000, 150, 420
NORMAL = 2  # minReplicas in the chart, and what make end-sale sets

started = time.monotonic()
changes: list[tuple[float, int]] = []
stop = threading.Event()


def ready_pods() -> int:
    status = json.loads(cluster.kubectl("get", "deploy/api", "-o", "json"))["status"]
    return status.get("readyReplicas", 0)


def watch() -> None:
    while not stop.wait(1):
        pods = ready_pods()
        if not changes or changes[-1][1] != pods:
            changes.append((time.monotonic() - started, pods))


def make(target: str) -> None:
    began = time.monotonic()
    subprocess.run(["make", "--silent", target], cwd=ROOT, check=True)
    print(f"make {target} took {time.monotonic() - began:.0f} s")


# Without this, a plain kill would skip the finally blocks and leave the sale prepared.
signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))
prepared = "--prepared" in sys.argv
minimum = json.loads(cluster.kubectl("get", "hpa/api", "-o", "json"))["spec"]["minReplicas"]
if minimum != NORMAL:
    sys.exit(f"The API minimum is {minimum}, not {NORMAL}. End the sale first with make end-sale.")
assert ready_pods() == NORMAL, "wait until the API is back at its minimum"
with load_test(100) as (prom, conn, events):
    thread = threading.Thread(target=watch)
    try:
        try:
            if prepared:
                make("prepare-sale")
            started = time.monotonic()
            thread.start()
            missed = step(prom, conn, events, USERS, SECONDS)
            ended = time.monotonic() - started
        finally:
            if prepared:
                make("end-sale")
        deadline = time.monotonic() + SHRINK_LIMIT
        while ready_pods() > NORMAL and time.monotonic() < deadline:
            time.sleep(2)
        time.sleep(3)
    finally:
        stop.set()
        if thread.is_alive():
            thread.join()
print("ready API pods:", ", ".join(f"{pods} at {at:.0f} s" for at, pods in changes))
print(f"load started at 0 s and ended by {ended:.0f} s")
if prepared:
    assert not missed, missed
else:
    # The run includes the time when there were too few pods, so p95 may miss its target.
    assert set(missed) <= {"p95"}, missed
    assert max(pods for _, pods in changes) > NORMAL, "the API did not grow"
assert changes[-1][1] == NORMAL, "the API did not return to its minimum"
print("PASS")
