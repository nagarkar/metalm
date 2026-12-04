"""lm-sync against throwaway remotes and a fake `gh`: what it updates, what it leaves alone, what it warns about."""

from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FAKE_GH = """#!/usr/bin/env bash
[ -f "$FAKE_GITHUB/down" ] && { echo "HTTP 401: Bad credentials" >&2; exit 1; }
case "$1 $2" in
  "repo list") cat "$FAKE_GITHUB/list.json" ;;
  "repo clone") git clone --quiet "$FAKE_GITHUB/${3##*/}.git" "$4" ;;
  *) echo "unexpected: gh $*" >&2; exit 2 ;;
esac
"""


def git(path: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null")
    return subprocess.run(["git", *identity, "-C", str(path), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


class World:
    """A folder of bare remotes standing in for GitHub, one other Mac that pushes, and this Mac's checkouts."""

    def __init__(self, tmp: Path) -> None:
        self.github, self.other, self.root, self.bin = tmp / "github", tmp / "other", tmp / "repos", tmp / "bin"
        for folder in (self.github, self.other, self.root, self.bin):
            folder.mkdir()
        (self.bin / "gh").write_text(FAKE_GH)
        (self.bin / "gh").chmod(0o755)
        self.listed: list[dict[str, object]] = []
        self.list()

    def list(self, *rows: dict[str, object]) -> None:
        self.listed += rows
        (self.github / "list.json").write_text(json.dumps(self.listed))

    def remote(self, name: str, here: bool = True, **flags: bool) -> Path:
        """A repo on GitHub with one commit, and (unless here=False) its checkout on this Mac."""
        bare = self.github / f"{name}.git"
        bare.mkdir()
        git(bare, "init", "--quiet", "--bare", "--initial-branch=main")
        git(self.other, "clone", "--quiet", str(bare), name)
        self.push(name, "README.md", "one\n")
        self.list({"nameWithOwner": f"owner/{name}", "isArchived": False, "isEmpty": False, **flags})
        if here:
            git(self.root, "clone", "--quiet", str(bare), name)
        return self.root / name

    def push(self, name: str, file: str, text: str) -> str:
        """The other Mac commits to main and pushes."""
        tree = self.other / name
        (tree / file).write_text(text)
        git(tree, "add", "-A")
        git(tree, "commit", "--quiet", "-m", f"change {file}")
        git(tree, "push", "--quiet", "origin", "HEAD:main")
        return git(tree, "rev-parse", "HEAD")

    def sync(self, *flags: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "FAKE_GITHUB": str(self.github)}
        return subprocess.run(
            [str(ROOT / "bin/lm-sync"), "--repos-only", "--root", str(self.root), *flags], check=False, capture_output=True, text=True, env=env
        )

    def rows(self, *flags: str) -> dict[str, dict]:
        result = self.sync("--json", *flags)
        assert result.stdout, result.stderr
        return {row["repo"]: row for row in json.loads(result.stdout)["repos"]}


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def head(path: Path) -> str:
    return git(path, "rev-parse", "HEAD")


@pytest.mark.cuj(
    "The owner sits down at a Mac and runs lm-sync: missing repos are cloned, the rest move to what the other Mac pushed, and a rerun changes nothing."
)
def test_sync_clones_missing_repos_and_fast_forwards_the_rest(world: World) -> None:
    behind = world.remote("behindlm")
    world.remote("newLM", here=False)
    world.remote("website", here=False)
    world.remote("oldlm", here=False, isArchived=True)
    world.remote("emptylm", here=False, isEmpty=True)
    pushed = world.push("behindlm", "a.txt", "a\n")

    first = world.sync()
    assert first.returncode == 0, first.stderr
    assert head(behind) == pushed and (behind / "a.txt").exists()
    assert (world.root / "newLM/README.md").exists()
    assert sorted(p.name for p in world.root.iterdir()) == ["behindlm", "newLM"]
    assert "1 updated, 1 cloned" in first.stdout

    again = world.sync()
    assert again.stdout == "2 repos: 2 current\nnext: nothing to do\n"


def test_dry_run_writes_nothing(world: World) -> None:
    """Source: cli.md#output-and-errors: --dry-run prints what would change and writes nothing, not even a fetch."""
    behind = world.remote("behindlm")
    world.remote("newlm", here=False)
    world.push("behindlm", "a.txt", "a\n")
    refs = git(behind, "for-each-ref")
    rows = world.rows("--dry-run")
    assert {name: row["state"] for name, row in rows.items()} == {"behindlm": "would update", "newlm": "would clone"}
    assert git(behind, "for-each-ref") == refs and not (behind / ".git/FETCH_HEAD").exists()
    assert not (world.root / "newlm").exists()


def test_uncommitted_work_stops_the_update_and_is_kept(world: World) -> None:
    path = world.remote("dirtylm")
    before = head(path)
    world.push("dirtylm", "a.txt", "a\n")
    (path / "README.md").write_text("mine\n")
    row = world.rows()["dirtylm"]
    assert (row["state"], row["warnings"]) == ("skipped", ["1 uncommitted file"])
    assert head(path) == before and (path / "README.md").read_text() == "mine\n"


def test_an_untracked_file_is_kept_whether_or_not_the_update_wants_its_name(world: World) -> None:
    clear, taken = world.remote("clearlm"), world.remote("takenlm")
    for name in ("clearlm", "takenlm"):
        world.push(name, "a.txt", "theirs\n")
    (clear / "notes.txt").write_text("mine\n")
    (taken / "a.txt").write_text("mine\n")
    rows = world.rows()
    assert rows["clearlm"]["state"] == "updated" and (clear / "notes.txt").read_text() == "mine\n"
    assert rows["takenlm"]["state"] == "failed" and (taken / "a.txt").read_text() == "mine\n"
    assert world.sync().returncode == 1


def test_an_ignored_local_file_is_not_overwritten_by_an_update(world: World) -> None:
    """Source: lm-sync's CLI contract: repository updates preserve local work."""
    path = world.remote("ignoredlm")
    before = head(path)
    (path / ".git/info/exclude").write_text("notes.txt\n")
    (path / "notes.txt").write_text("local notes\n")
    assert git(path, "status", "--porcelain") == ""
    world.push("ignoredlm", "notes.txt", "incoming notes\n")

    result = world.sync("--json")

    assert (path / "notes.txt").read_text() == "local notes\n"
    assert head(path) == before
    assert result.returncode == 1, result.stderr
    row = json.loads(result.stdout)["repos"][0]
    assert row["state"] == "failed"
    assert row["detail"].startswith("fast-forward:")


def test_a_diverged_main_is_left_alone(world: World) -> None:
    path = world.remote("splitlm")
    world.push("splitlm", "a.txt", "theirs\n")
    git(path, "commit", "--quiet", "--allow-empty", "-m", "mine")
    before = head(path)
    row = world.rows()["splitlm"]
    assert row["state"] == "skipped" and "diverged" in row["detail"]
    assert row["warnings"] == ["1 unpushed commit on main"]
    assert head(path) == before


def test_a_checkout_on_another_branch_is_fetched_but_not_moved(world: World) -> None:
    path = world.remote("branchlm")
    git(path, "switch", "--quiet", "-c", "topic")
    before = head(path)
    pushed = world.push("branchlm", "a.txt", "a\n")
    row = world.rows()["branchlm"]
    assert (row["state"], row["detail"]) == ("skipped", "checkout is on topic, not main")
    assert head(path) == before and git(path, "rev-parse", "origin/main") == pushed


def test_work_only_on_this_mac_is_listed_until_it_is_pushed(world: World) -> None:
    """A linked worktree inside the checkout reports its own work and does not count as an untracked file."""
    path = world.remote("worklm")
    tree = path / ".claude/worktrees/topic"
    git(path, "worktree", "add", "--quiet", "-b", "topic", str(tree))
    assert world.rows()["worklm"]["warnings"] == []

    git(tree, "commit", "--quiet", "--allow-empty", "-m", "mine")
    (tree / "draft.txt").write_text("draft\n")
    (path / "README.md").write_text("stashed\n")
    git(path, "stash")
    assert world.rows()["worklm"]["warnings"] == ["1 untracked file in worktree topic", "1 unpushed commit on topic", "1 stashed change"]

    git(tree, "push", "--quiet", "origin", "topic")
    (tree / "draft.txt").unlink()
    git(path, "stash", "drop")
    assert world.rows()["worklm"]["warnings"] == []


def test_a_github_failure_still_updates_local_checkouts_and_exits_one(world: World) -> None:
    path = world.remote("heldlm")
    pushed = world.push("heldlm", "a.txt", "a\n")
    (world.github / "down").touch()
    result = world.sync()
    assert result.returncode == 1 and result.stderr.startswith("error: cannot list GitHub repos") and "Run: gh auth status" in result.stderr
    assert head(path) == pushed


def test_one_failing_repo_does_not_stop_the_others(world: World) -> None:
    broken, fine = world.remote("brokenlm"), world.remote("finelm")
    git(broken, "remote", "set-url", "origin", str(world.github / "brokenlm-gone.git"))
    pushed = world.push("finelm", "a.txt", "a\n")
    world.remote("blockedlm", here=False)
    (world.root / "blockedlm").mkdir()
    result = world.sync()
    assert result.returncode == 1 and "fix the failed repos" in result.stdout
    assert "brokenlm   failed: fetch: " in result.stdout and "blockedlm  failed: " in result.stdout
    assert head(fine) == pushed


def test_usage_errors_exit_one(world: World) -> None:
    """Source: cli.md#output-and-errors: exit 1 on any error, with `error:` and the fix."""
    for flags in (("--bogus",), ("--root", str(world.root / "nowhere"))):
        result = world.sync(*flags)
        assert result.returncode == 1 and result.stderr.startswith("error: ") and "Run: " in result.stderr


def test_it_parses_on_the_python_a_new_mac_has() -> None:
    for name in ("lm_sync", "lm_sync_other_mac"):
        ast.parse((ROOT / f"tools/{name}.py").read_text(), feature_version=(3, 9))
