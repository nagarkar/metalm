"""Label diagnostics preserve lookup arguments and missing-label ordering."""

import json

import pytest

from metalm_ops import doctor, status
from metalm_ops.improve.run import LABELS

NAMES = [name for name, _, _ in LABELS]


@pytest.mark.parametrize(
    "code, output, expected",
    [
        (0, json.dumps([{"name": name} for name in reversed(NAMES)]), []),
        (0, json.dumps([{"name": NAMES[0]}, {"name": NAMES[0]}, {"name": "unrelated"}]), NAMES[1:]),
        (0, "[]", NAMES),
        (1, json.dumps([{"name": name} for name in NAMES]), NAMES),
        (0, "not JSON", NAMES),
        (0, "null", NAMES),
        (0, "[{}]", NAMES),
        (0, json.dumps([{"name": NAMES[0]}, {}]), NAMES),
    ],
)
@pytest.mark.parametrize("github", ["example/project", "nagarkar/metalm"])
def test_missing_improve_labels(monkeypatch, code, output, expected, github):
    calls = []

    def run(argv):
        calls.append(argv)
        return code, output

    monkeypatch.setattr(status, "gh", lambda: "/test/gh")
    monkeypatch.setattr(status, "_run", run)

    assert doctor._missing_improve_labels(github) == expected
    assert calls == [["/test/gh", "label", "list", "--repo", github, "--limit", "1000", "--json", "name"]]
