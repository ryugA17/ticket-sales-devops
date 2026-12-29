"""Checks that change or empty the database must refuse any cluster but the local kind one."""

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

CHECKS = Path(__file__).parents[1] / "checks"


@pytest.fixture
def other_cluster():
    """Something on this machine that is not the kind cluster, such as a tunnel to a real one."""
    server = socket.create_server(("127.0.0.1", 0))
    contacts = []

    def accept():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            contacts.append(1)
            conn.close()

    threading.Thread(target=accept, daemon=True).start()
    yield f"https://127.0.0.1:{server.getsockname()[1]}", contacts
    server.close()


@pytest.mark.parametrize(
    "command",
    [
        ["capacity.py", "hot", "10"],
        ["autoscale.py"],
        ["lock_time.py", "10"],
        ["worker_rate.py"],
        ["alerts.py"],
        ["quiet.py"],
        ["incidents.py"],
        ["laptop.py"],
        ["rollbacks.py"],
        ["faults.py", "start", "worker-stop"],
        ["faults.py", "clear"],
        ["drill.py", "worker-stop"],
        ["drain.py"],
        ["cluster_changes.py"],
        ["baseline.py", "--cluster"],
    ],
    ids=lambda command: command[0],
)
def test_a_kind_context_that_points_elsewhere_is_refused(command, other_cluster, tmp_path):
    address, contacts = other_cluster
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [{"name": "c", "cluster": {"server": address}}],
        "users": [{"name": "u", "user": {}}],
        "contexts": [{"name": "kind-tickets", "context": {"cluster": "c", "user": "u"}}],
    }
    file = tmp_path / "config"
    file.write_text(json.dumps(config))
    result = subprocess.run(
        [sys.executable, str(CHECKS / command[0]), *command[1:]],
        env=os.environ | {"KUBECONFIG": str(file)},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode != 0
    assert "Refused" in result.stderr
    assert not contacts, "the other cluster was contacted"
