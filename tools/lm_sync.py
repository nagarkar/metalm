#!/usr/bin/env python3
"""lm-sync: bring every *lm checkout on this Mac level with GitHub, and say what is not on GitHub yet.

Run it before starting work, on each Mac (guidelines/operations.md#two-macs). For every repo of the
signed-in GitHub account whose name ends in "lm" (any case):

- no checkout here: clone it (archived and empty repos are left out);
- a checkout: fetch, then fast-forward the default branch;
- uncommitted files, commits on no remote branch and stashes, in the checkout and its worktrees: a warning.

It only ever adds. It never merges, rebases, stashes, resets, pushes, deletes or prunes: a checkout it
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

DEFAULT_ROOT = "~/workspace/repos"
NAME = re.compile(r"lm$", re.IGNORECASE)
JOBS = 8  # parallel repos: network waits, not CPU
GH_LIMIT = 1000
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
    code, out, _ = git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return out.split("/", 1)[1] if code == 0 and "/" in out else "main"


def sync(path: Path, dry_run: bool) -> Row:
    """Fetch and fast-forward one checkout. `dry_run` asks GitHub for the branch's commit and writes nothing."""
    try:
        return _sync(path, dry_run)
    except InspectionError as error:
        return Row(path.name, "failed", f"cannot inspect local work: {error}")


def _sync(path: Path, dry_run: bool) -> Row:
    name = path.name
    if not origin_name(path):
        return Row(name, "skipped", "has no origin remote", only_here(path))
    branch = default_branch(path)
    upstream = f"refs/remotes/origin/{branch}"
    if dry_run:
        code, out, err = git(path, "ls-remote", "--exit-code", "origin", f"refs/heads/{branch}")
        target = out.split("\t")[0]
        if code != 0:
            return Row(name, "failed", f"cannot read origin/{branch}: {reason(err)}", only_here(path))
    else:
        code, _, err = git(path, "fetch", "--quiet", "origin")
        if code != 0:
            return Row(name, "failed", f"fetch: {reason(err)}", only_here(path))
        code, target, _ = git(path, "rev-parse", "--verify", "--quiet", upstream)
        if code != 0:
            return Row(name, "failed", f"origin has no branch {branch}", only_here(path))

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
    code, _, err = git(path, "-c", "merge.autoStash=false", "merge", "--quiet", "--ff-only", target)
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
        description="Clone missing *lm repos, fast-forward the rest, and warn about work that is only on this Mac. Never overwrites, pushes or deletes.",
        epilog="example: lm-sync --dry-run",
    )
    p.add_argument("--dry-run", action="store_true", help="print what would change; write nothing")
    p.add_argument("--json", action="store_true", help="print the board as one JSON object")
    p.add_argument("--root", type=Path, default=Path(DEFAULT_ROOT), help=f"folder that holds the checkouts (default {DEFAULT_ROOT})")
    return p


def next_step(rows: list[Row], error: str, dry_run: bool) -> str:
    if error:
        return "gh auth status"
    if any(r.state == "failed" for r in rows):
        return "fix the failed repos, then run lm-sync again"
    if any(r.warnings for r in rows):
        return "commit and push the work listed, on a branch, before switching Macs"
    if dry_run and any(r.state.startswith("would") for r in rows):
        return "lm-sync"
    return "nothing to do"


def board(rows: list[Row], step: str) -> str:
    width = max((len(r.repo) for r in rows), default=0)
    lines = []
    for r in rows:
        if r.state != "current" or r.warnings:
            lines.append(f"{r.repo:<{width}}  {r.state}" + (f": {r.detail}" if r.detail else ""))
            lines += [f"{'':<{width}}  ! {w}" for w in r.warnings]
    counts = [f"{n} {state}" for state in STATES if (n := sum(r.state == state for r in rows))]
    return "\n".join([*lines, f"{plural(len(rows), 'repo')}: {', '.join(counts) or 'none'}", f"next: {step}"])


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = args.root.expanduser()
    if not root.is_dir():
        print(f"error: {root} is not a folder. Run: mkdir -p {root}", file=sys.stderr)
        return 1
    rows, error = sync_all(root, args.dry_run)
    step = next_step(rows, error, args.dry_run)
    if args.json:
        print(json.dumps({"root": str(root), "dry_run": args.dry_run, "repos": [asdict(r) for r in rows], "error": error, "next": step}))
    else:
        print(board(rows, step))
    if error:
        print(f"error: cannot list GitHub repos, so none were cloned: {error}. Run: gh auth status", file=sys.stderr)
    return 1 if error or any(r.state == "failed" for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
