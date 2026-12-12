"""Shared improvement settings retain their validation and normalized values."""

import pytest

from metalm_ops.config import ConfigError, Improve, parse


def _data(settings):
    return {"label_prefix": "com.example", "port": 8700, "backup": {"local_dir": "backups"}, "improve": settings}


@pytest.mark.parametrize(
    "settings, expected",
    [
        ({}, Improve()),
        (
            {"slots": ["08:00", "18:30"], "decay": [1, 1, 0.5, 0.5, 0, 0, 0], "lines_per_run": 20, "quota_target_percent": 75},
            Improve(slots=("08:00", "18:30"), decay=(1.0, 1.0, 0.5, 0.5, 0.0, 0.0, 0.0), lines_per_run=20, quota_target_percent=75),
        ),
    ],
)
def test_shared_settings_normalization(settings, expected):
    result = parse(_data(settings)).improve
    assert result == expected
    assert isinstance(result.slots, tuple)
    assert isinstance(result.decay, tuple)
    assert all(isinstance(value, float) for value in result.decay)


@pytest.mark.parametrize(
    "settings, message",
    [
        ({"slots": ["24:00"]}, "improve.slots: expected 1 to 8 HH:MM times"),
        ({"slots": ["18:00", "08:00"]}, "improve.slots: must be strictly increasing"),
        ({"decay": [1] * 6}, "improve.decay: expected seven finite numbers between 0 and 1"),
        ({"lines_per_run": 0}, "improve.lines_per_run: must be positive"),
        ({"quota_target_percent": 101}, "improve.quota_target_percent: expected 0 to 100"),
    ],
)
def test_shared_settings_errors_precede_repository_validation(settings, message):
    with pytest.raises(ConfigError) as error:
        parse(_data({**settings, "repo": [{}]}))
    assert str(error.value) == message
