"""The app must never be able to open more connections than Postgres accepts."""

from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).parents[2] / "deploy" / "chart"
POSTGRES_LIMIT = 100  # the default, which the chart does not change
RESERVED = 3  # kept by Postgres for superusers, also a default
ADMINS = 3
MIGRATION = 1  # or the test orders, which come after it
MONITOR = 2  # one for each reading, and two pods during a rollout


@pytest.mark.parametrize("overrides", [None, "values-local.yaml"])
def test_every_pool_full_during_a_rollout_stays_below_the_limit(overrides):
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    if overrides:
        for part, changes in yaml.safe_load((CHART / overrides).read_text()).items():
            values[part] |= changes
    api, worker = values["api"], values["worker"]
    pods = (
        # The API keeps one more connection for its readiness check.
        api["autoscaling"]["maxReplicas"] * (api["poolSize"] + 1)
        + worker["replicas"] * worker["poolSize"]
    )
    # In the worst rollout every old pod is still finishing when every new one is running.
    assert 2 * pods + MIGRATION + MONITOR + RESERVED + ADMINS <= POSTGRES_LIMIT
