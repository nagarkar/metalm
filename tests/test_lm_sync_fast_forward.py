"""Preserve fast-forward results through the public sync entry point."""

import importlib
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "merge_code,moved,has_venv,count,state,detail",
    [
        (1, "", False, "2", "failed", "fast-forward: error: update refused"),
        (0, "", True, "1", "updated", "1 commit"),
        (0, "pyproject.toml", False, "2", "updated", "2 commits"),
        (0, "pyproject.toml", True, "2", "updated", "2 commits; pyproject.toml changed, reinstall the venv"),
    ],
)
def test_sync_fast_forward_results(tmp_path, monkeypatch, merge_code, moved, has_venv, count, state, detail):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    lm_sync = importlib.import_module("lm_sync")
    path = tmp_path / "samplelm"
    path.mkdir()
    if has_venv:
        (path / ".venv").mkdir()
    warnings = ["1 stashed change"]
    monkeypatch.setattr(lm_sync, "origin_name", lambda path: "samplelm")
    monkeypatch.setattr(lm_sync, "default_branch", lambda path: "main")
    monkeypatch.setattr(lm_sync, "only_here", lambda path: warnings)
    monkeypatch.setattr(lm_sync, "worktrees", lambda path: [path])
    monkeypatch.setattr(lm_sync, "changes", lambda path, trees: (0, 0))
    expected = [
        (("fetch", "--quiet", "origin"), (0, "", "")),
        (("rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"), (0, "target", "")),
        (("symbolic-ref", "--short", "-q", "HEAD"), (0, "main", "")),
        (("merge-base", "--is-ancestor", "target", "HEAD"), (1, "", "")),
        (("cat-file", "-e", "target^{commit}"), (0, "", "")),
        (("merge-base", "--is-ancestor", "HEAD", "target"), (0, "", "")),
        (("rev-parse", "HEAD"), (0, "before", "")),
        (("rev-list", "--count", "HEAD..target"), (0, count, "")),
        (
            ("-c", "merge.autoStash=false", "merge", "--quiet", "--ff-only", "--no-overwrite-ignore", "target"),
            (merge_code, "", "error: update refused" if merge_code else ""),
        ),
    ]
    if not merge_code:
        expected.append((("diff", "--name-only", "before", "HEAD", "--", "*pyproject.toml"), (0, moved, "")))

    def git(checkout, *args):
        assert checkout == path
        command, result = expected.pop(0)
        assert args == command
        return result

    monkeypatch.setattr(lm_sync, "git", git)
    assert lm_sync.sync(path, False) == lm_sync.Row("samplelm", state, detail, warnings)
    assert not expected
