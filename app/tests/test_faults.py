"""Each fault can start twice and clear twice, against a cluster that is only a few values."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "checks"))
import faults

NODES = ["tickets-worker2", "tickets-worker3"]
NORMAL = {"image.tag": "build-1", "api.poolSize": 5, "incidentBot.repository": "me/shop"}


class FakeCluster:
    def __init__(self):
        self.releases = [dict(NORMAL)]
        self.status = "deployed"  # of the newest release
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

    def all_values(self, revision=0):
        nested = {"worker": {"replicas": 3}}
        for key, value in self.releases[revision - 1].items():
            part, name = key.split(".", 1)
            nested.setdefault(part, {})[name] = value
        return nested

    def values(self, part):
        return self.all_values()[part]

    def configure(self, *settings, note="", safe=True):
        changes = dict(s.split("=") for s in settings)
        if "api.poolSize" in changes:
            changes["api.poolSize"] = int(changes["api.poolSize"])
        self.releases.append(self.releases[-1] | changes)

    def helm(self, action, *args):
        if action == "history":
            newest = len(self.releases)
            return json.dumps(
                [
                    {"revision": n, "status": self.status if n == newest else "superseded"}
                    for n in range(1, newest + 1)
                ]
            )
        assert action == "rollback"
        self.releases.append(self.releases[int(args[1]) - 1])
        self.status = "deployed"
        return ""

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
    assert cluster.releases[-1]["image.tag"] == "build-2"


@pytest.mark.parametrize("name", ["bad-release", "connections"])
def test_clear_finds_a_fault_under_a_later_change(name, cluster):
    faults.start(cluster, name)
    cluster.configure("api.autoscaling.minReplicas=2")  # make end-sale
    assert not faults.is_normal(cluster)
    faults.clear(cluster)
    assert cluster.releases[-1] == NORMAL


@pytest.mark.parametrize("status", ["failed", "pending-upgrade", "pending-rollback"])
def test_clear_undoes_a_change_that_stopped_halfway(status, cluster, monkeypatch):
    monkeypatch.setattr(faults.subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=1))
    cluster.configure("image.tag=build-2")
    cluster.status = status
    faults.clear(cluster)
    assert cluster.releases[-1] == NORMAL


def test_clear_does_not_touch_a_helm_that_still_runs(cluster, monkeypatch):
    monkeypatch.setattr(faults.subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=0))
    cluster.configure("image.tag=build-2")
    cluster.status = "pending-upgrade"
    with pytest.raises(RuntimeError, match="Another Helm"):
        faults.clear(cluster)


def test_clear_never_goes_back_to_a_fake_github(cluster):
    cluster.configure("incidentBot.repository=check/1")
    cluster.configure("incidentBot.repository=me/shop")
    cluster.status = "failed"
    faults.clear(cluster)
    assert cluster.releases[-1] == NORMAL


def test_a_check_killed_while_it_switched_to_the_fake_github(cluster, monkeypatch):
    monkeypatch.setattr(faults.subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=1))
    cluster.configure("incidentBot.repository=check/1")
    cluster.status = "pending-upgrade"
    faults.roll_back(cluster)
    assert cluster.releases[-1] == NORMAL


def test_a_rehearsal_goes_back_to_its_own_fake_github(cluster):
    cluster.configure("incidentBot.repository=check/1")
    faults.start(cluster, "bad-release")
    faults.clear(cluster)
    assert cluster.values("incidentBot")["repository"] == "check/1"


def test_a_failed_deploy_goes_back_only_to_a_real_release(cluster):
    assert faults.can_go_back(cluster)
    cluster.configure("image.tag=build-2")
    cluster.status = "failed"
    assert faults.can_go_back(cluster)  # Helm takes the one before it
    cluster.status = "deployed"
    cluster.configure("incidentBot.repository=check/1")
    assert not faults.can_go_back(cluster)
    cluster.configure("incidentBot.repository=me/shop")
    faults.start(cluster, "connections")
    assert not faults.can_go_back(cluster)
