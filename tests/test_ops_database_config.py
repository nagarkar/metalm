"""Preserve database configuration results and validation precedence through parse."""

from pathlib import Path

import pytest

from metalm_ops.config import ConfigError, Database, parse


@pytest.fixture
def data():
    return {"label_prefix": "com.example", "port": 8700, "backup": {"local_dir": "backups"}}


def test_database_entries_preserve_order_paths_and_defaults(data, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert parse(data).databases == ()
    data["database"] = []
    assert parse(data).databases == ()
    data["database"] = [
        {"repo": "blm", "name": "store", "path": "~/store.sqlite"},
        {"repo": "alm", "name": "store", "path": "relative.sqlite"},
    ]
    assert parse(data).databases == (
        Database("blm", "store", tmp_path / "store.sqlite"),
        Database("alm", "store", Path("relative.sqlite")),
    )


@pytest.mark.parametrize(
    "rows, message",
    [
        ([None], "database[0]: expected a table"),
        ([{"extra": 1}], "database[0]: unknown key 'extra'"),
        ([{}], "database[0]: repo is required"),
        ([{"repo": "alm"}], "database[0]: name is required"),
        ([{"repo": "alm", "name": "store"}], "database[0]: path is required"),
        ([{"repo": "alm", "name": "store", "path": 1}], "database[0].path: expected str, got int"),
        ([{"repo": "ALM", "name": "store", "path": "a"}], "database[0]: repo and name must be lowercase letters, digits, - or _"),
        ([{"repo": "alm", "name": "Store", "path": "a"}], "database[0]: repo and name must be lowercase letters, digits, - or _"),
        ([{"repo": "alm", "name": "store", "path": "a"}] * 2, "database[1]: alm/store is listed twice"),
    ],
)
def test_database_errors_precede_repository_errors(data, rows, message):
    data.update(database=rows, repo=[{}])
    with pytest.raises(ConfigError) as error:
        parse(data)
    assert str(error.value) == message
