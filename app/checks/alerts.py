"""Cause a real fault for each alert and time how long the alert takes to fire and to clear."""

import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
import psycopg
from cluster import Cluster
from fake_bot import fake_github
from prometheus import Prometheus, forward, prometheus
from traffic import Traffic

LIMIT = 300

cluster = Cluster()


@dataclass
class Fault:
    alert: str
    cause: str
    start: Callable[[], object]
    repair: Callable[[], object]


def scale(workload: str, replicas: int, namespace: str = "default") -> Callable[[], str]:
    return lambda: cluster.kubectl("scale", "-n", namespace, workload, f"--replicas={replicas}")


def sql(statement: str) -> Callable[[], list]:
    return lambda: cluster.query(statement)


def app_node() -> str:
    """The app node that runs an API pod."""
    return cluster.kubectl(
        "get", "pods", "-l", "app.kubernetes.io/component=api",
        "-o", "jsonpath={.items[0].spec.nodeName}",
    )  # fmt: skip


def docker(*args: str) -> Callable[[], object]:
    return lambda: subprocess.run(["docker", *args], check=True, stdout=subprocess.DEVNULL)


class EventLock:
    """Holds the row lock of one event for 0.9 of every second."""

    def __init__(self, event: int):
        self._event = event
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._hold)

    def _hold(self) -> None:
        password = cluster.kubectl(
            "get", "secret", "tickets-db", "-o", "go-template={{.data.password | base64decode}}"
        )
        with (
            forward("pod/postgres-0", 15440, 5432, namespace="default"),
            psycopg.connect(
                f"postgresql://tickets:{password}@127.0.0.1:15440/tickets", autocommit=True
            ) as conn,
        ):
            while not self._stop.is_set():
                with conn.transaction():
                    conn.execute("SELECT 1 FROM events WHERE id = %s FOR UPDATE", (self._event,))
                    time.sleep(0.9)
                time.sleep(0.05)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()


def group_one() -> tuple[int, list[Fault]]:
    """Faults that need kube-state-metrics and the monitor."""
    hot, other = cluster.new_event(1_000_000), cluster.new_event(100)
    lock, node = EventLock(hot), app_node()
    return hot, [
        Fault(
            "SeatCountMismatch",
            "add 1 to one seat count by hand",
            sql(f"UPDATE events SET reserved = reserved + 1 WHERE id = {other}"),
            sql(f"UPDATE events SET reserved = reserved - 1 WHERE id = {other}"),
        ),
        Fault("HighLatency", "hold the lock of a hot event", lock.start, lock.stop),
        Fault("NodeNotReady", "stop an app node", docker("stop", node), docker("start", node)),
    ]


def group_two() -> tuple[int, list[Fault]]:
    """Parts of the monitoring stop."""
    ksm = "deploy/monitoring-kube-state-metrics"
    return cluster.new_event(1_000_000), [
        Fault(
            "SeatCheckMissing",
            "stop the monitor",
            scale("deploy/monitor", 0),
            scale("deploy/monitor", 1),
        ),
        Fault(
            "MonitoringDataMissing",
            "stop kube-state-metrics",
            scale(ksm, 0, "monitoring"),
            scale(ksm, 1, "monitoring"),
        ),
    ]


def group_three() -> tuple[int, list[Fault]]:
    """Nothing serves buyers or finishes orders."""
    image = cluster.kubectl("get", "deploy/api", "-o", "jsonpath={..containers[0].image}")
    return cluster.new_event(1_000_000), [
        Fault(
            "OrderBacklog",
            "stop every payment worker",
            scale("deploy/worker", 0),
            scale("deploy/worker", 3),
        ),
        Fault(
            "PodCrashLooping",
            "start a pod that always crashes",
            lambda: cluster.kubectl(
                "create", "deployment", "crash-test", f"--image={image}", "--", "false"
            ),
            lambda: cluster.kubectl("delete", "deployment", "crash-test"),
        ),
        Fault("ApiDown", "stop every API pod", scale("deploy/api", 0), scale("deploy/api", 2)),
    ]


def group_four() -> tuple[int, list[Fault]]:
    """The API and the monitor run, but their queries fail."""
    return cluster.new_event(1_000_000), [
        Fault(
            "HighErrorRate",
            "rename the orders table",
            sql("ALTER TABLE orders RENAME TO orders_gone"),
            sql("ALTER TABLE orders_gone RENAME TO orders"),
        ),
        Fault("SeatCheckMissing", "same fault, monitor still up", lambda: None, lambda: None),
    ]


def wait_for(read: Callable[[], set[str]], change: Callable[[set[str]], None], done) -> None:
    deadline = time.monotonic() + LIMIT
    while not done():
        change(read())
        if time.monotonic() > deadline:
            return
        time.sleep(1)


def run(prom: Prometheus, manager: str, event: int, faults: list[Fault]) -> bool:
    expected = {fault.alert for fault in faults}
    print(f"== {', '.join(sorted(expected))}")
    assert not prom.firing(), f"already firing: {prom.firing()}"
    started, fired, cleared, repaired = {}, {}, {}, {}
    began = time.time()
    delivered: set[str] = set()

    def see_firing(now: set[str]) -> None:
        alerts = httpx.get(f"{manager}/api/v2/alerts").raise_for_status().json()
        delivered.update(alert["labels"]["alertname"] for alert in alerts)
        for alert in now & expected:
            fired.setdefault(alert, time.time())

    def see_cleared(now: set[str]) -> None:
        for alert in (expected & fired.keys()) - now:
            cleared.setdefault(alert, time.time())

    with Traffic(event):
        time.sleep(3)
        try:
            for fault in faults:
                at = time.time()
                fault.start()
                started[fault.alert] = at
            wait_for(prom.firing, see_firing, lambda: expected <= fired.keys() & delivered)
        finally:
            # One failed repair must not stop the others. A fault that never began needs none.
            problems = []
            for fault in faults:
                if fault.alert in started:
                    try:
                        fault.repair()
                    except Exception as error:
                        problems.append(error)
                    repaired[fault.alert] = time.time()
            if problems:
                raise ExceptionGroup("repairs that failed", problems)
        wait_for(prom.firing, see_cleared, lambda: fired.keys() <= cleared.keys())
    wait_for(prom.firing, lambda _: None, lambda: not prom.firing())

    for fault in faults:
        name = fault.alert
        to_fire = f"{fired[name] - started[name]:.0f} s" if name in fired else "NEVER"
        to_clear = f"{cleared[name] - repaired[name]:.0f} s" if name in cleared else "NEVER"
        print(
            f"   {name:<22} {fault.cause:<34} fired after {to_fire:>6},"
            f" in Alertmanager: {name in delivered}, cleared {to_clear} after the repair"
        )
    others = prom.alerts_since(began, "firing").keys() - expected
    print(f"   other alerts that fired as well: {sorted(others) or 'none'}")
    return expected == fired.keys() == cleared.keys() and expected <= delivered


groups = [group_one, group_two, group_three, group_four]
chosen = [int(n) for n in sys.argv[1:]] or [1, 2, 3, 4]
with (
    fake_github(cluster),
    prometheus() as prom,
    forward("service/alertmanager-operated", 19093, 9093) as manager,
):
    passed = [run(prom, manager, *groups[n - 1]()) for n in chosen]
    cluster.check_seats()
    cluster.check_monitoring_pods()
print("PASS" if all(passed) else "FAIL")
sys.exit(not all(passed))
