"""Jump from no load to 4,000 users.

Without options, API pods must grow from the minimum and return to it afterwards. With
--prepared, `make prepare-sale` runs first, and then every target must be met from the start.
"""

import json
import subprocess
import sys
import threading
import time

from capacity import cluster, load_test, step
from stack import ROOT

USERS, SECONDS, SHRINK_LIMIT = 4000, 150, 420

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


prepared = "--prepared" in sys.argv
minimum = json.loads(cluster.kubectl("get", "hpa/api", "-o", "json"))["spec"]["minReplicas"]
assert ready_pods() == minimum, "wait until the API is back at its minimum"
with load_test(100) as (prom, conn, events):
    if prepared:
        make("prepare-sale")
    thread = threading.Thread(target=watch)
    thread.start()
    try:
        started = time.monotonic()
        missed = step(prom, conn, events, USERS, SECONDS)
        ended = time.monotonic() - started
        if prepared:
            make("end-sale")
        deadline = time.monotonic() + SHRINK_LIMIT
        while ready_pods() > minimum and time.monotonic() < deadline:
            time.sleep(2)
        time.sleep(3)
    finally:
        stop.set()
        thread.join()
print("ready API pods:", ", ".join(f"{pods} at {at:.0f} s" for at, pods in changes))
print(f"load started at 0 s and ended by {ended:.0f} s")
if prepared:
    assert not missed, missed
else:
    # The run includes the time when there were too few pods, so p95 may miss its target.
    assert set(missed) <= {"p95"}, missed
    assert max(pods for _, pods in changes) > minimum, "the API did not grow"
assert changes[-1][1] == minimum, "the API did not return to its minimum"
print("PASS")
