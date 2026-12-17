"""Preserve improvement threshold values and validation precedence through parse."""

import pytest

from metalm_ops.config import ConfigError, parse
from metalm_ops.improve.signals import THRESHOLDS


@pytest.fixture
def data():
    return {
        "label_prefix": "com.example",
        "port": 8700,
        "backup": {"local_dir": "backups"},
        "repo": [{"name": "alm", "path": "alm", "github": "example/alm"}],
        "improve": {"repo": [{"name": "alm", "test": "{venv}/bin/pytest {worktree}"}]},
    }


def test_threshold_defaults_and_overrides_are_preserved(data):
    assert parse(data).improve.repos[0].thresholds == {}
    row = data["improve"]["repo"][0]
    for limits in ({}, {next(iter(THRESHOLDS)): 1}, {next(iter(THRESHOLDS)): 2.5}):
        row["thresholds"] = limits
        assert parse(data).improve.repos[0].thresholds == limits


@pytest.mark.parametrize("value", [True, 0, -1, "2", None])
def test_invalid_threshold_precedes_next_repository_error(data, value):
    key = next(iter(THRESHOLDS))
    data["improve"]["repo"][0]["thresholds"] = {key: value}
    data["improve"]["repo"].append({})
    with pytest.raises(ConfigError) as error:
        parse(data)
    assert str(error.value) == f"improve.repo[0].thresholds.{key}: expected a positive number"


def test_unknown_threshold_precedes_invalid_value(data):
    data["improve"]["repo"][0]["thresholds"] = {"__unknown_threshold__": 0}
    with pytest.raises(ConfigError) as error:
        parse(data)
    assert str(error.value) == f"improve.repo[0].thresholds: unknown '__unknown_threshold__'; expected {', '.join(THRESHOLDS)}"
