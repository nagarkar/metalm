from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "local_reason,remote_reason,expected_reason",
    [
        ("per Mac", "", None),
        ("", "per Mac", None),
        ("local exclusion", "", "local exclusion"),
        ("", "remote exclusion", "remote exclusion"),
        ("local exclusion", "remote exclusion", "local exclusion"),
        ("per Mac", "remote exclusion", None),
        ("local exclusion", "per Mac", "local exclusion"),
    ],
)
def test_plan_keeps_blocked_items_despite_explicit_take(monkeypatch, local_reason, remote_reason, expected_reason):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import lm_sync_other_mac as other

    key = "workspace/repos/alm/.env#TOKEN"
    here = {
        "state": {"salt": "shared", "items": {}},
        "items": {key: {"value": "local"}},
        "kept": {key: local_reason},
    }
    there = {
        "state": {"salt": "shared", "items": {}},
        "items": {key: {"value": "remote"}},
        "kept": {key: remote_reason},
    }

    result = other.plan(here, there, {key: "here"})

    assert result == {
        "here": [],
        "there": [],
        "settle": {key: f"{other.ONE_SIDED}; on the other: {expected_reason}"} if expected_reason else {},
        "state": {"salt": "shared", "items": {}},
        "known": {key},
    }
