"""The jump test must put the cluster back to its normal size, however it ends."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

CHECKS = Path(__file__).parents[1] / "checks"

# Stands in for the cluster and the load. MODE says how the load test ends.
FAKE_CAPACITY = """
import json, os, signal, time
from contextlib import contextmanager
from pathlib import Path

STATE = Path(os.environ["STATE"])


class cluster:
    def kubectl(*args):
        pods = json.loads(STATE.read_text())["pods"]
        return json.dumps({"spec": {"minReplicas": pods}, "status": {"readyReplicas": pods}})


@contextmanager
def load_test(count):
    yield None, None, None


def step(*args):
    mode = os.environ["MODE"]
    if mode == "fails":
        raise AssertionError("orders were lost")
    if mode != "ends":
        os.kill(os.getpid(), getattr(signal, mode))
        time.sleep(5)
    return []
"""
FAKE_MAKE = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

file = Path(os.environ["STATE"])
state = json.loads(file.read_text())
state["made"].append(sys.argv[-1])
state["pods"] = {{"prepare-sale": 6, "end-sale": 2}}[sys.argv[-1]]
file.write_text(json.dumps(state))
sys.exit(os.environ["MODE"] == "prepare fails" and sys.argv[-1] == "prepare-sale")
"""


@pytest.fixture
def planned_sale(tmp_path):
    (tmp_path / "capacity.py").write_text(FAKE_CAPACITY)
    (tmp_path / "make").write_text(FAKE_MAKE)
    (tmp_path / "make").chmod(0o755)
    # Python puts the folder of a script first, so the script runs next to the fake.
    for name in ("autoscale.py", "stack.py"):
        (tmp_path / name).symlink_to(CHECKS / name)

    def _run(mode: str, pods: int = 2) -> tuple[subprocess.CompletedProcess, dict]:
        state = tmp_path / "state"
        state.write_text(json.dumps({"pods": pods, "made": []}))
        code = f"import sys; sys.path[:0] = [{str(tmp_path)!r}]; sys.argv[1:] = ['--prepared']\n"
        code += "import runpy; runpy.run_path(sys.path[0] + '/autoscale.py', run_name='__main__')"
        result = subprocess.run(
            [sys.executable, "-c", code],
            env=os.environ
            | {"STATE": str(state), "MODE": mode, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
            capture_output=True, text=True, timeout=30,
            # A shell starts background jobs with Ctrl+C ignored, and children inherit that.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )  # fmt: skip
        return result, json.loads(state.read_text())

    return _run


@pytest.mark.parametrize(
    ("mode", "returncode"),
    [
        ("ends", 0),
        ("fails", 1),
        ("prepare fails", 1),
        ("SIGINT", -signal.SIGINT),
        ("SIGTERM", 128 + signal.SIGTERM),
    ],
)
def test_the_sale_always_ends(planned_sale, mode, returncode):
    result, state = planned_sale(mode)
    assert result.returncode == returncode, result.stderr
    assert ("PASS" in result.stdout) == (mode == "ends")
    assert state == {"pods": 2, "made": ["prepare-sale", "end-sale"]}


def test_a_sale_that_is_already_prepared_is_left_alone(planned_sale):
    result, state = planned_sale("ends", pods=6)
    assert result.returncode != 0
    assert "make end-sale" in result.stderr
    assert state == {"pods": 6, "made": []}
