"""A failed Git inventory must be a failed sync, never a clean bill of health."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "failed_command, exit_code, message",
    [
        (("worktree", "list", "--porcelain"), 128, "fatal: cannot read worktrees"),
        (("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"), 128, "fatal: index file corrupt"),
        (("symbolic-ref", "-q", "HEAD"), 128, "fatal: cannot read HEAD"),
        (("for-each-ref", "--format=%(refname)", "refs/heads"), 128, "fatal: cannot read references"),
        (("rev-list", "--count", "refs/heads/main", "--not", "--remotes"), 124, "timed out after 600s"),
        (("stash", "list"), 128, "fatal: cannot read stashes"),
    ],
)
@pytest.mark.parametrize("dry_run", [False, True])
def test_failed_local_work_inspection_is_reported(monkeypatch, failed_command, exit_code, message, dry_run):
    """Source: lm-sync lists work only on this Mac; CLI errors must not be reported as success."""
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import lm_sync

    commit = "a" * 40
    replies = {
        ("config", "--get", "remote.origin.url"): "https://github.com/owner/examplelm.git",
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): "origin/main",
        ("ls-remote", "--exit-code", "origin", "refs/heads/main"): f"{commit}\trefs/heads/main",
        ("worktree", "list", "--porcelain"): f"worktree {ROOT}\nHEAD {commit}\nbranch refs/heads/main\n",
        ("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"): "",
        ("symbolic-ref", "-q", "HEAD"): "refs/heads/main",
        ("symbolic-ref", "--short", "-q", "HEAD"): "main",
        ("for-each-ref", "--format=%(refname)", "refs/heads"): "refs/heads/main",
        ("rev-list", "--count", "refs/heads/main", "--not", "--remotes"): "0",
        ("rev-list", "--count", "HEAD", "--not", "--remotes"): "0",
        ("stash", "list"): "",
        ("merge-base", "--is-ancestor", commit, "HEAD"): "",
        ("fetch", "--quiet", "origin"): "",
        ("rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"): commit,
    }

    def reply(tree, *args):
        if args == failed_command:
            return exit_code, "", message
        return 0, replies[args], ""

    monkeypatch.setattr(lm_sync, "git", reply)

    row = lm_sync.sync(ROOT, dry_run=dry_run)
    assert row.state == "failed"
    assert message in row.detail
    assert lm_sync.next_step([row], "", dry_run, {}, "") == "fix the failed repos, then run lm-sync again"
