"""Remote lookup preserves preview commands, failure reporting and local warnings."""

from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "dry_run, failed_step, detail",
    [
        (True, 0, ""),
        (False, 0, ""),
        (True, 1, "cannot read origin/trunk: fatal: unavailable"),
        (False, 1, "fetch: fatal: unavailable"),
        (False, 2, "origin has no branch trunk"),
    ],
)
def test_sync_remote_lookup(monkeypatch, tmp_path, dry_run, failed_step, detail):
    """Resolve the same commit, or report the same failure before checking ancestry."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import lm_sync

    path = tmp_path / "examplelm"
    warnings = ["1 stashed change"]
    monkeypatch.setattr(lm_sync, "origin_name", lambda checkout: "examplelm")
    monkeypatch.setattr(lm_sync, "default_branch", lambda checkout: "trunk")
    monkeypatch.setattr(lm_sync, "only_here", lambda checkout: warnings)
    if dry_run:
        steps = [
            (("ls-remote", "--exit-code", "origin", "refs/heads/trunk"), (0, "abc123\trefs/heads/trunk", "")),
        ]
    else:
        steps = [
            (("fetch", "--quiet", "origin"), (0, "", "")),
            (("rev-parse", "--verify", "--quiet", "refs/remotes/origin/trunk"), (0, "abc123", "")),
        ]
    if failed_step:
        steps = steps[:failed_step]
        steps[-1] = (steps[-1][0], (1, "", "fatal: unavailable"))
    else:
        steps.extend(
            [
                (("symbolic-ref", "--short", "-q", "HEAD"), (0, "trunk", "")),
                (("merge-base", "--is-ancestor", "abc123", "HEAD"), (0, "", "")),
            ]
        )

    def git(checkout, *args):
        assert checkout == path
        expected, result = steps.pop(0)
        assert args == expected
        return result

    monkeypatch.setattr(lm_sync, "git", git)
    row = lm_sync.sync(path, dry_run)
    assert row == lm_sync.Row("examplelm", "failed" if failed_step else "current", detail, warnings)
    assert not steps
