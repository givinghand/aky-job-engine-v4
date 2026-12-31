from __future__ import annotations

import pytest

from operators.core.config import OperatorConfig, OperatorMode


@pytest.fixture
def env(monkeypatch):
    for name in ("AKY_MODE", "AKY_OPERATOR_MODE"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def mode() -> OperatorMode:
    return OperatorConfig.from_env(bridge_url="https://p.example", bridge_token="x").mode


def test_aky_mode_is_read_and_nothing_means_dry_run(env):
    assert mode() is OperatorMode.DRY_RUN
    env.setenv("AKY_MODE", "dry_run")
    assert mode() is OperatorMode.DRY_RUN


def test_two_names_that_disagree_stop_the_operator(env):
    env.setenv("AKY_MODE", "DRY_RUN")
    env.setenv("AKY_OPERATOR_MODE", "LIVE")
    with pytest.raises(ValueError, match="disagree"):
        mode()


def test_a_wrong_value_is_refused(env):
    env.setenv("AKY_MODE", "TEST")
    with pytest.raises(ValueError, match="AKY_MODE"):
        mode()
