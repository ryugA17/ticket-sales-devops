"""Each fault can start twice and clear twice, against a cluster that is only a few values."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "checks"))
import faults

NODES = ["tickets-worker2", "tickets-worker3"]
NORMAL = {"image.tag": "build-1"}


class FakeCluster:
    def __init__(self):
        self.releases = [dict(NORMAL)]
        self.notes = ["Install complete"]
        self.workers = 3
        self.stopped = set()

    def docker(self, action, *args, stdin=None):
        node = args[-1]
        if action == "stop":
            self.stopped.add(node)
        elif action == "start":
            self.stopped.discard(node)
        elif action == "inspect":
            return "false\n" if node in self.stopped else "true\n"
        return ""

    def values(self, part):
        return {"image": {"tag": self.releases[-1]["image.tag"]}, "worker": {"replicas": 3}}[part]

    def configure(self, *settings, note="Upgrade complete"):
        self.notes.append(note)
        self.releases.append(self.releases[-1] | dict(s.split("=") for s in settings))

    def helm(self, action, *args):
        if action == "history":
            return json.dumps(
                [
                    {"revision": n, "status": "deployed", "description": note}
                    for n, note in enumerate(self.notes, 1)
                ]
            )
        if action == "rollback":
            self.releases.append(self.releases[int(args[1]) - 1])
            self.notes.append(f"Rollback to {args[1]}")
            return ""
        raise AssertionError(action)

    def kubectl(self, *args, stdin=None):
        match args:
            case ["get", "nodes", *_]:
                return "".join(f"node/{node}\n" for node in NODES)
            case ["get", "pods", *_]:
                pods = [{"metadata": {}, "spec": {"nodeName": node}} for node in NODES]
                return json.dumps({"items": pods})
            case ["get", "deploy/worker", *_]:
                return str(self.workers)
            case ["scale", "deploy/worker", count]:
                self.workers = int(count.removeprefix("--replicas="))
        return ""

    def health(self):
        return self.releases[-1], self.workers, set(self.stopped)


@pytest.fixture
def cluster(monkeypatch):
    fake = FakeCluster()
    monkeypatch.setattr(faults, "docker", fake.docker)
    monkeypatch.setattr(faults, "load_image", lambda tag: None)
    return fake


@pytest.mark.parametrize("name", faults.FAULTS)
def test_a_fault_starts_twice_and_clears_twice(name, cluster):
    normal = (NORMAL, 3, set())
    faults.start(cluster, name)
    broken = cluster.health()
    assert broken != normal
    assert not faults.is_normal(cluster)
    faults.start(cluster, name)
    assert cluster.health() == broken
    faults.clear(cluster)
    assert cluster.health() == normal
    assert faults.is_normal(cluster)
    releases = len(cluster.releases)
    faults.clear(cluster)
    assert cluster.health() == normal
    assert len(cluster.releases) == releases


def test_clear_keeps_a_release_that_is_newer_than_the_fault(cluster):
    faults.start(cluster, "bad-release")
    cluster.helm("rollback", "tickets", "1")
    cluster.configure("image.tag=build-2")
    faults.clear(cluster)
    assert cluster.releases[-1] == {"image.tag": "build-2"}
