#!/usr/bin/env python3
"""lm-sync: the one command to run when you sit down at a Mac (guidelines/operations.md#two-macs).

It brings every *lm checkout here level with GitHub, levels keys, gitignored config and Claude's shared memory notes
with the other Mac (tools/lm_sync_other_mac.py), and says what work is still only on one of them.

For every repo of the signed-in GitHub account whose name ends in "lm" (any case):

- no checkout here: clone it (archived and empty repos are left out);
- a checkout: fetch, then fast-forward the default branch;
- uncommitted files, commits on no remote branch and stashes, in the checkout and its worktrees: a warning.

For the repos it only ever adds. It never merges, rebases, stashes, resets, pushes, deletes or prunes: a checkout it
cannot fast-forward is left exactly as it was and named, with the reason.

Standard library only, and it runs on the Python that ships with the Xcode command line tools (3.9):
a new Mac has no venv yet when it first needs this.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import lm_sync_other_mac as other_mac

DEFAULT_ROOT = "~/workspace/repos"
OTHER_MAC = "lm-other-mac"  # an SSH host the owner defines in ~/.ssh/config on each Mac; no address in git
NAME = re.compile(r"lm$", re.IGNORECASE)
JOBS = 8  # parallel repos: network waits, not CPU
GH_LIMIT = 1000
SHOWN = 4  # warnings per repo on the board
TIMEOUT_S = 600  # one git or gh command; a first clone is the slow one


@dataclass
class Row:
    """What happened to one repo. `state` is one of STATES; `warnings` is work that exists only on this Mac."""

    repo: str
    state: str
    detail: str = ""
    warnings: list[str] = field(default_factory=list)


STATES = ("current", "updated", "cloned", "would update", "would clone", "skipped", "failed")


def _env() -> dict[str, str]:
    # GIT_DIR and friends are set inside a git hook and would point every command at that one repo.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return {**env, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GH_PROMPT_DISABLED": "1", "LC_ALL": "C"}


def run(*command: str) -> tuple[int, str, str]:
    """Exit code, stdout, stderr. Never prompts; a missing command or a timeout is a failure, not a traceback."""
    try:
        done = subprocess.run(command, check=False, capture_output=True, text=True, errors="replace", env=_env(), stdin=subprocess.DEVNULL, timeout=TIMEOUT_S)
    except FileNotFoundError:
        return 127, "", f"{command[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {TIMEOUT_S}s"
    return done.returncode, done.stdout.rstrip("\n"), done.stderr.strip()


def git(path: Path, *args: str) -> tuple[int, str, str]:
    return run("git", "-C", str(path), *args)


def reason(err: str) -> str:
    """The line of git's stderr that says why."""
    lines = [line.strip() for line in err.splitlines() if line.strip()]
    return next((line for line in lines if line.startswith(("fatal:", "error:"))), lines[-1] if lines else "no reason given")


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


# --- what exists ---------------------------------------------------------------------------------


def on_github() -> tuple[list[str], str]:
    """`owner/name` of every repo to have here, and an error ("" when the list is complete)."""
    code, out, err = run("gh", "repo", "list", "--limit", str(GH_LIMIT), "--json", "nameWithOwner,isArchived,isEmpty")
    if code != 0:
        return [], reason(err)
    rows = json.loads(out)
    return sorted(r["nameWithOwner"] for r in rows if NAME.search(r["nameWithOwner"]) and not r["isArchived"] and not r["isEmpty"]), ""


def checkouts(root: Path) -> list[Path]:
    """Main checkouts under root named *lm. A linked worktree has a `.git` file, and belongs to its main checkout."""
    return sorted((p for p in root.iterdir() if NAME.search(p.name) and (p / ".git").is_dir()), key=lambda p: p.name.lower())


def origin_name(path: Path) -> str:
    _, url, _ = git(path, "config", "--get", "remote.origin.url")
    return re.sub(r"\.git$", "", url.rstrip("/")).rsplit("/", 1)[-1].lower()


# --- work that exists only on this Mac -----------------------------------------------------------


class InspectionError(RuntimeError):
    """A Git check could not determine which work exists only on this Mac."""


def inspect_git(path: Path, *args: str) -> str:
    code, out, err = git(path, *args)
    if code != 0:
        raise InspectionError(f"{args[0]}: {reason(err)}")
    return out


def worktrees(path: Path) -> list[Path]:
    """The main checkout first, then every linked worktree whose folder still exists."""
    out = inspect_git(path, "worktree", "list", "--porcelain")
    found = [Path(line[len("worktree ") :]) for line in out.splitlines() if line.startswith("worktree ")]
    return [p for p in found if p.is_dir()]


def changes(tree: Path, trees: list[Path]) -> tuple[int, int]:
    """(tracked files changed, untracked files). A worktree kept inside the checkout is not an untracked file."""
    out = inspect_git(tree, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    nested = {str(t.resolve()) for t in trees}
    tracked = untracked = 0
    for entry in filter(None, out.split("\0")):
        if not entry.startswith("??"):
            tracked += 1
        elif str((tree / entry[3:]).resolve()) not in nested:
            untracked += 1
    return tracked, untracked


def unpushed(tree: Path, ref: str) -> int:
    """Commits on ref that no remote-tracking branch has."""
    return int(inspect_git(tree, "rev-list", "--count", ref, "--not", "--remotes"))


def only_here(path: Path) -> list[str]:
    trees = worktrees(path)
    found = []
    for tree in trees:
        where = "" if tree == trees[0] else f" in worktree {tree.name}"
        tracked, untracked = changes(tree, trees)
        if tracked:
            found.append(f"{plural(tracked, 'uncommitted file')}{where}")
        if untracked:
            found.append(f"{plural(untracked, 'untracked file')}{where}")
        code, _, err = git(tree, "symbolic-ref", "-q", "HEAD")
        if code not in (0, 1):
            raise InspectionError(f"symbolic-ref: {reason(err)}")
        if code == 1 and (count := unpushed(tree, "HEAD")):
            found.append(f"{plural(count, 'unpushed commit')} on a detached HEAD{where}")
    branches = inspect_git(path, "for-each-ref", "--format=%(refname)", "refs/heads")
    for ref in branches.splitlines():
        if count := unpushed(path, ref):
            found.append(f"{plural(count, 'unpushed commit')} on {ref[len('refs/heads/') :]}")
    stashes = inspect_git(path, "stash", "list")
    if stashes:
        found.append(plural(len(stashes.splitlines()), "stashed change"))
    return found


# --- one repo ------------------------------------------------------------------------------------


def default_branch(path: Path) -> str:
    """Return the branch from local origin/HEAD in the checkout at `path`, or "main" if the lookup fails or its output has no slash."""
    code, out, _ = git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return out.split("/", 1)[1] if code == 0 and "/" in out else "main"


def sync(path: Path, dry_run: bool) -> Row:
    """Fetch and fast-forward one checkout. `dry_run` asks GitHub for the branch's commit and writes nothing."""
    try:
        return _sync(path, dry_run)
    except InspectionError as error:
        return Row(path.name, "failed", f"cannot inspect local work: {error}")


def _remote_target(path: Path, branch: str, dry_run: bool) -> tuple[str, str]:
    """Return the remote commit and an empty error, or an empty commit and the failure message."""
    upstream = f"refs/remotes/origin/{branch}"
    if dry_run:
        code, out, err = git(path, "ls-remote", "--exit-code", "origin", f"refs/heads/{branch}")
        target = out.split("\t")[0]
        if code != 0:
            return "", f"cannot read origin/{branch}: {reason(err)}"
    else:
        code, _, err = git(path, "fetch", "--quiet", "origin")
        if code != 0:
            return "", f"fetch: {reason(err)}"
        code, target, _ = git(path, "rev-parse", "--verify", "--quiet", upstream)
        if code != 0:
            return "", f"origin has no branch {branch}"
    return target, ""


def _sync(path: Path, dry_run: bool) -> Row:
    name = path.name
    if not origin_name(path):
        return Row(name, "skipped", "has no origin remote", only_here(path))
    branch = default_branch(path)
    target, error = _remote_target(path, branch, dry_run)
    if error:
        return Row(name, "failed", error, only_here(path))

    warnings = only_here(path)
    _, head, _ = git(path, "symbolic-ref", "--short", "-q", "HEAD")
    if head != branch:
        return Row(name, "skipped", f"checkout is on {head or 'a detached HEAD'}, not {branch}", warnings)
    if git(path, "merge-base", "--is-ancestor", target, "HEAD")[0] == 0:
        return Row(name, "current", "", warnings)
    known = git(path, "cat-file", "-e", f"{target}^{{commit}}")[0] == 0
    if known and git(path, "merge-base", "--is-ancestor", "HEAD", target)[0] != 0:
        return Row(name, "skipped", f"{branch} has diverged from origin/{branch}", warnings)
    if changes(path, worktrees(path))[0]:
        return Row(name, "skipped", f"behind origin/{branch}, with uncommitted files", warnings)
    if dry_run:
        return Row(name, "would update", f"{branch} is behind origin/{branch}", warnings)

    _, before, _ = git(path, "rev-parse", "HEAD")
    _, count, _ = git(path, "rev-list", "--count", f"HEAD..{target}")
    code, _, err = git(path, "-c", "merge.autoStash=false", "merge", "--quiet", "--ff-only", "--no-overwrite-ignore", target)
    if code != 0:
        return Row(name, "failed", f"fast-forward: {reason(err)}", warnings)
    detail = plural(int(count), "commit")
    _, moved, _ = git(path, "diff", "--name-only", before, "HEAD", "--", "*pyproject.toml")
    if moved and (path / ".venv").exists():
        detail += "; pyproject.toml changed, reinstall the venv"
    return Row(name, "updated", detail, warnings)


def clone(full_name: str, root: Path, dry_run: bool) -> Row:
    name = full_name.rsplit("/", 1)[-1]
    target = root / name
    if target.exists() or target.is_symlink():
        return Row(name, "failed", f"{target} exists and is not a checkout; move it aside")
    if dry_run:
        return Row(name, "would clone")
    code, _, err = run("gh", "repo", "clone", full_name, str(target), "--", "--quiet")
    return Row(name, "cloned") if code == 0 else Row(name, "failed", f"clone: {reason(err)}")


def sync_all(root: Path, dry_run: bool) -> tuple[list[Row], str]:
    """Every repo's row, by name, and the error that kept GitHub's list from being read ("" when it was)."""
    local = checkouts(root)
    have = {p.name.lower() for p in local} | {origin_name(p) for p in local}
    wanted, error = on_github()
    missing = [full for full in wanted if full.rsplit("/", 1)[-1].lower() not in have]
    with ThreadPoolExecutor(JOBS) as pool:
        rows = list(pool.map(lambda p: sync(p, dry_run), local)) + list(pool.map(lambda n: clone(n, root, dry_run), missing))
    return sorted(rows, key=lambda r: r.repo.lower()), error


# --- command line --------------------------------------------------------------------------------


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # usage errors exit 1 (guidelines/cli.md#output-and-errors)
        print(f"error: {message}. Run: lm-sync --help", file=sys.stderr)
        raise SystemExit(1)


def build_parser() -> argparse.ArgumentParser:
    p = Parser(
        prog="lm-sync",
        description="Level this Mac with GitHub and with the other Mac: *lm repos, keys and gitignored config, Claude's shared memory notes. "
        "Then list work that is only on one Mac. A repo is never overwritten, pushed or deleted; a key or note is backed up before it changes.",
        epilog="example: lm-sync --dry-run",
    )
    p.add_argument("--dry-run", action="store_true", help="print what would change; write nothing")
    p.add_argument("--json", action="store_true", help="print the board as one JSON object")
    p.add_argument("--root", type=Path, default=Path(DEFAULT_ROOT), help=f"folder that holds the checkouts (default {DEFAULT_ROOT})")
    p.add_argument("--other-mac", default=OTHER_MAC, metavar="HOST", help=f"SSH host of the other Mac (default {OTHER_MAC}, from ~/.ssh/config)")
    p.add_argument("--repos-only", action="store_true", help="leave the other Mac out: no keys, config or notes")
    p.add_argument(
        "--take",
        nargs=2,
        action="append",
        default=[],
        metavar=("SIDE", "ID"),
        help="settle an item that differs on both Macs: `here` keeps this Mac's, `there` the other's; ID as the board prints it; repeatable",
    )
    return p


def _other_mac_next_step(other: dict[str, Any], other_error: str, dry_run: bool) -> str:
    """Recovery or preview guidance for the other Mac, or empty when neither applies."""
    if other_error:
        return "see the error, then run lm-sync again"
    if other.get("failed"):
        return "fix what could not be copied, then run lm-sync again"
    if other.get("to_settle"):
        choice = next((row for row in other["to_settle"] if row["take"]), None)
        return (
            f"lm-sync --take here|there '{choice['id']}'"
            if choice
            else "make what is named alike on both Macs (a note: the same scope), then run lm-sync again"
        )
    if dry_run and (other.get("copied_here") or other.get("copied_there")):
        return "lm-sync"
    return ""


def next_step(rows: list[Row], error: str, dry_run: bool, other: dict[str, Any], other_error: str) -> str:
    if error:
        return "gh auth status"
    if any(r.state == "failed" for r in rows):
        return "fix the failed repos, then run lm-sync again"
    if step := _other_mac_next_step(other, other_error, dry_run):
        return step
    if any(r.warnings for r in rows) or other.get("unfinished_there"):
        return "commit and push the work listed, on a branch, before switching Macs"
    if dry_run and any(r.state.startswith("would") for r in rows):
        return "lm-sync"
    return "nothing to do"


def shortened(warnings: list[str]) -> list[str]:
    """Old branches must not push this run's news off the screen."""
    more = len(warnings) - SHOWN
    return warnings if more <= 1 else [*warnings[:SHOWN], f"and {more} more (--json lists them)"]


def other_mac_lines(other: dict[str, Any], dry_run: bool) -> list[str]:
    would = "would be " if dry_run else ""
    lines = []
    for side in ("here", "there"):
        for row in other[f"copied_{side}"]:
            lines.append(f"  {would}{row['what']} {side}: {row['title']}")
    for row in other["failed"]:
        lines.append(f"  ! not copied {row['side']}: {row['title']}: {row['why']}")
    for row in other["to_settle"]:
        lines.append(f"  ! {row['title']}: {row['why']}. ID: {row['id']}")
    for repo, work in other["unfinished_there"].items():
        lines.append(f"  ! only there: {repo}: {', '.join(shortened(work))}")
    counts = [f"{len(other['copied_here'])} {would}copied here", f"{len(other['copied_there'])} {would}copied there"]
    if other["to_settle"]:
        counts.append(f"{len(other['to_settle'])} to settle")
    return [*lines, f"keys, config and notes: {', '.join(counts)}; {len(other['kept_per_mac'])} stay per Mac (--json lists them)"]


def board(rows: list[Row], step: str, other: dict[str, Any], dry_run: bool) -> str:
    width = max((len(r.repo) for r in rows), default=0)
    lines = []
    for r in rows:
        if r.state != "current" or r.warnings:
            lines.append(f"{r.repo:<{width}}  {r.state}" + (f": {r.detail}" if r.detail else ""))
            lines += [f"{'':<{width}}  ! {w}" for w in shortened(r.warnings)]
    counts = [f"{n} {state}" for state in STATES if (n := sum(r.state == state for r in rows))]
    second = other_mac_lines(other, dry_run) if other else []
    return "\n".join([*lines, f"{plural(len(rows), 'repo')}: {', '.join(counts) or 'none'}", *second, f"next: {step}"])


def main(argv: list[str] | None = None) -> int:
    """Run synchronization or its preview using argv (process arguments when None), and print a text or JSON report.

    Return 0 on success or 1 for an invalid root, invalid --take side, or a reported synchronization failure.
    """
    args = build_parser().parse_args(argv)
    root = args.root.expanduser()
    if not root.is_dir():
        print(f"error: {root} is not a folder. Run: mkdir -p {root}", file=sys.stderr)
        return 1
    takes = {item: side for side, item in args.take}
    if any(side not in ("here", "there") for side in takes.values()):
        print("error: --take needs here or there, then an ID. Run: lm-sync --help", file=sys.stderr)
        return 1
    rows, error = sync_all(root, args.dry_run)
    other: dict[str, Any] = {}
    other_error = ""
    if not args.repos_only:
        # After the repos: a checkout cloned just now can take its keys in the same run.
        try:
            other = other_mac.level(args.other_mac, root, takes, args.dry_run)
        except other_mac.OtherMacError as problem:
            other_error = str(problem)
    step = next_step(rows, error, args.dry_run, other, other_error)
    if args.json:
        result = {"root": str(root), "dry_run": args.dry_run, "repos": [asdict(r) for r in rows], "error": error}
        print(json.dumps({**result, "other_mac": other, "other_mac_error": other_error, "next": step}))
    else:
        print(board(rows, step, other, args.dry_run))
    if error:
        print(f"error: cannot list GitHub repos, so none were cloned: {error}. Run: gh auth status", file=sys.stderr)
    if other_error:
        fix = f"ssh {args.other_mac} true (is it awake, and is the host in ~/.ssh/config?), or lm-sync --repos-only"
        print(f"error: keys, config and notes were not compared with the other Mac: {other_error}. Run: {fix}", file=sys.stderr)
    return 1 if error or other_error or other.get("failed") or any(r.state == "failed" for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
