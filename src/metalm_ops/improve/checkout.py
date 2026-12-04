"""Bring a repository's live checkout level with origin/main, then restart what runs its code.

Git decides whether an update fits: it fast-forwards around uncommitted files and changes nothing at all when the
update would touch one of them. Nothing here stashes, merges, rebases, resets or switches branches.
"""

from __future__ import annotations

import subprocess
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from metalm_ops import status as health
from metalm_ops.config import Repo
from metalm_ops.improve import process

HEALTH_WAIT_S = 45.0  # a restarted server that has not answered /health by then did not come back
TARGET = "refs/remotes/origin/main"


@dataclass(frozen=True, slots=True)
class Row:
    name: str
    state: str  # current | updated | would update | skipped | failed
    detail: str
    attention: bool = False  # the owner should hear about it

    @property
    def updated(self) -> bool:
        return self.state == "updated"


def _run(arguments: list[str], cwd: Path, log: Path | None) -> subprocess.CompletedProcess[str]:
    result = process.run(arguments, cwd=cwd)
    if log is not None:
        with log.open("a") as output:
            output.write(f"{' '.join(arguments)[:200]}: exit {result.returncode}\n{result.stdout or ''}{result.stderr or ''}\n")
    return result


def blockers(message: str) -> list[str]:
    """The files git names when an update would overwrite them: it indents each with a tab."""
    return [line.strip() for line in message.splitlines() if line.startswith("\t")]


def installed(pyproject: str) -> dict:
    """The parts of a pyproject.toml that a venv was built from; lint and test settings need no reinstall."""
    try:
        data = tomllib.loads(pyproject)
    except tomllib.TOMLDecodeError:
        return {"unreadable": pyproject}
    project = data.get("project", {})
    keys = ("requires-python", "dependencies", "optional-dependencies", "scripts", "gui-scripts", "entry-points")
    return {"build-system": data.get("build-system"), **{key: project.get(key) for key in keys}}


def _unhealthy(ports: tuple[int, ...], sleep: Callable[[float], None]) -> str:
    """The first port that never answers /health, as status words it; empty when all do."""
    deadline = time.monotonic() + HEALTH_WAIT_S
    for port in ports:
        while (check := health.health(port)).level != health.GREEN:
            if time.monotonic() > deadline:
                return check.detail
            sleep(0.5)
    return ""


def update(repository: Repo, deploy: str = "", *, dry_run: bool = False, log: Path | None = None, sleep: Callable[[float], None] = time.sleep) -> Row:
    """Update one checkout and restart its servers. A dry run reads GitHub and writes nothing."""
    name, path = repository.name, repository.path

    def git(*arguments: str) -> subprocess.CompletedProcess[str]:
        return _run(["git", *arguments], path, log)

    if dry_run:
        answer = git("ls-remote", "--exit-code", "origin", "refs/heads/main")
        target = answer.stdout.split("\t")[0]
    else:
        answer = git("fetch", "--quiet", "origin", f"+refs/heads/main:{TARGET}")
        target = TARGET
    if answer.returncode:
        return Row(name, "failed", f"cannot read origin/main: {(answer.stderr or answer.stdout).strip()}", attention=True)
    if git("merge-base", "--is-ancestor", target, "HEAD").returncode == 0:
        return Row(name, "current", "already has origin/main")
    branch = git("branch", "--show-current").stdout.strip()
    if branch != "main":
        return Row(name, "skipped", f"on {branch or 'a detached HEAD'}, not main", attention=True)
    if dry_run:
        return Row(name, "would update", "behind origin/main")
    if git("merge-base", "--is-ancestor", "HEAD", target).returncode:
        return Row(name, "skipped", "main has commits that are not on GitHub", attention=True)

    before = git("rev-parse", "HEAD").stdout.strip()
    # Gitignored files (.env, data) count as the owner's too: git overwrites those by default.
    merged = git("-c", "merge.autoStash=false", "merge", "--quiet", "--ff-only", "--no-overwrite-ignore", target)
    if merged.returncode:
        message = (merged.stderr or merged.stdout).strip()
        files = blockers(merged.stderr or "")
        detail = f"the update also changes your uncommitted {', '.join(files)}" if files else f"git could not update it: {message}"
        return Row(name, "skipped" if files else "failed", detail, attention=True)

    count = git("rev-list", "--count", f"{before}..HEAD").stdout.strip()
    detail = f"{count} commit{'' if count == '1' else 's'}"
    old, new = (installed(git("show", f"{commit}:pyproject.toml").stdout) for commit in (before, "HEAD"))  # no such file reads as empty
    if old != new and (path / ".venv").exists():
        return _deployed(Row(name, "updated", f"{detail}; dependencies or commands changed: reinstall its venv", True), repository, deploy, log, sleep)
    return _deployed(Row(name, "updated", detail), repository, deploy, log, sleep)


def _deployed(row: Row, repository: Repo, deploy: str, log: Path | None, sleep: Callable[[float], None]) -> Row:
    if not deploy:
        return row
    try:
        result = _run(["/bin/sh", "-c", deploy], repository.path, log)
    except (OSError, subprocess.TimeoutExpired) as error:
        return Row(row.name, row.state, f"{row.detail}; deploy failed: {error}", True)
    if result.returncode:
        return Row(row.name, row.state, f"{row.detail}; deploy failed: {(result.stderr or result.stdout).strip()}", True)
    silent = _unhealthy(repository.ports, sleep)
    if silent:
        return Row(row.name, row.state, f"{row.detail}; restarted, but {silent}", True)
    return Row(row.name, row.state, f"{row.detail}; deployed", row.attention)
