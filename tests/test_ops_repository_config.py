"""Preserve repository configuration values and validation precedence through parse."""

from pathlib import Path

import pytest

from metalm_ops.config import ConfigError, Repo, parse


@pytest.fixture
def data():
    return {"label_prefix": "com.example", "port": 8700, "backup": {"local_dir": "backups"}}


def test_repository_entries_preserve_order_paths_and_defaults(data, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert parse(data).repos == ()
    data["repo"] = []
    assert parse(data).repos == ()
    data["repo"] = [
        {"name": "blm", "path": "~/blm", "github": "example/blm", "ports": [8701, 8702], "agents": ["com.example.blm"]},
        {"name": "alm", "path": "relative"},
    ]
    assert parse(data).repos == (
        Repo("blm", tmp_path / "blm", "example/blm", (8701, 8702), ("com.example.blm",)),
        Repo("alm", Path("relative")),
    )


@pytest.mark.parametrize(
    "rows, message",
    [
        ([None], "repo[0]: expected a table"),
        ([{"extra": 1}], "repo[0]: unknown key 'extra'"),
        ([{}], "repo[0]: name is required"),
        ([{"name": "alm"}], "repo[0]: path is required"),
        ([{"name": "alm", "path": 1}], "repo[0].path: expected str, got int"),
        ([{"name": "alm", "path": "a"}] * 2, "repo[1].name: 'alm' is listed twice"),
        ([{"name": "alm", "path": "a", "agents": ["bad label"], "ports": [0]}], "repo[0].agents: expected launch agent labels"),
        ([{"name": "alm", "path": "a", "ports": [True]}], "repo[0].ports: expected port numbers"),
        ([{"name": "alm", "path": "a", "ports": [0]}], "repo[0].ports: expected port numbers"),
        ([{"name": "alm", "path": "a", "ports": [65536]}], "repo[0].ports: expected port numbers"),
    ],
)
def test_repository_errors_precede_improvement_errors(data, rows, message):
    data.update(repo=rows, improve={"slots": []})
    with pytest.raises(ConfigError) as error:
        parse(data)
    assert str(error.value) == message
