#!/usr/bin/env python3
"""lm-remote-test: run a repo's full test suite on another Mac over SSH, and leave nothing behind there but a log.

Run it on the Mac you work on (guidelines/operations.md#two-macs). It sends the commit straight to the worker Mac
with `git push` over SSH, so a commit that is not on GitHub works too. The worker checks it out in a temporary
worktree, installs it, runs the tests and streams their output back; the exit code is the test command's own.
tools/lm_remote_test_worker.py is the worker's half, and says how it cleans up and what it keeps.

It never changes the checkout here: no branch, index or file, and no object is added. Hooks do not run on the push.
`--include-uncommitted` builds a commit of the working files in a temporary object folder and sends that.

The worker is an SSH host name, `lm-worker` unless `--worker` names another. The owner gives that name its address,
user and key in ~/.ssh/config, so none of them is in git.

How a repo is installed and tested is declared in lm-remote-test.ini at its root, read from the commit under test,
so a branch that changes its install brings the change along:

    [remote-test]
    sibling_repos = llmlm, corpuslm
    setup_command = python3.12 -m venv .venv && .venv/bin/pip install -e ../llmlm -e ../corpuslm -e ".[dev]"
    test_command = .venv/bin/pytest

Every key is optional; DEFAULT_SETTINGS is what a repo without the file gets. The commands are shell commands run at
the root of the worktree. Each sibling repo is sent at the commit its checkout here has, and lies beside the worktree.
metalm-ops has a `test` command too (ops.toml, [[improve.repo]]), but that file opts a repo into auto-improve, stays on
the live Mac, and has no install step because it borrows the checkout's .venv. A worker has no .venv to borrow.
An INI file because Python 3.9 reads no TOML. Standard library only, as in lm_sync.py.
"""

from __future__ import annotations

import argparse
import configparser
import contextlib
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from lm_remote_test_worker import RUN_REFS, STATE_FOLDER

DEFAULT_ROOT = "~/workspace/repos"
DEFAULT_WORKER = "lm-worker"
SETTINGS_FILE = "lm-remote-test.ini"
SETTINGS_SECTION = "remote-test"
DEFAULT_SETTINGS = {
    "sibling_repos": "",
    "setup_command": 'python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"',
    "test_command": ".venv/bin/pytest",
}
REPO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # it becomes a folder name and part of a ref on the worker
WORKER_PROGRAM = Path(__file__).resolve().with_name("lm_remote_test_worker.py")
WORKER_HOST = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._@-]*")
# The worker reads its program from standard input, which then stays open as the sign that this Mac is still there.
WORKER_START = "import sys; exec(compile(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())), 'lm_remote_test_worker.py', 'exec'))"
# BatchMode: no password prompt, which would hang. ServerAlive: notice a dead connection within a minute.
SSH_OPTIONS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4")
SIGN_OF_LIFE_SECONDS = 10  # well under the worker's SILENCE_LIMIT_SECONDS
CLEAN_UP_WAIT_SECONDS = 60


class UserError(Exception):
    """One readable line: what is wrong, and the command that fixes it."""


class Interrupted(Exception):
    """Ctrl-C, or a signal asking this process to end."""

    def __init__(self, signal_number: int) -> None:
        super().__init__(signal_number)
        self.exit_code = 128 + signal_number


@dataclass(frozen=True)
class Settings:
    sibling_repos: tuple[str, ...]
    setup_command: str
    test_command: str


@dataclass(frozen=True)
class Commit:
    """What is sent of one repo. `tested` differs from `committed` only when it holds uncommitted files too."""

    name: str
    checkout: Path
    tested: str
    committed: str


# --- what to send ----------------------------------------------------------------------------------


def clean_environment(**extra: str) -> dict[str, str]:
    # GIT_DIR and friends are set inside a git hook and would point every command at that one repo.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return {**environment, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C", **extra}


def git(checkout: Path, *arguments: str, **extra: str) -> tuple[int, str, str]:
    """Exit code, stdout, stderr. `extra` adds environment variables."""
    command = ["git", "-C", str(checkout), *arguments]
    done = subprocess.run(command, check=False, capture_output=True, text=True, errors="replace", env=clean_environment(**extra), stdin=subprocess.DEVNULL)
    return done.returncode, done.stdout.rstrip("\n"), done.stderr.strip()


def must_git(checkout: Path, *arguments: str, **extra: str) -> str:
    code, output, error = git(checkout, *arguments, **extra)
    if code != 0:
        raise UserError(f"git {arguments[0]} in {checkout}: {error or 'failed'}. Run: git -C {shlex.quote(str(checkout))} status")
    return output


def find_checkout(repo: str, root: Path) -> Path:
    """`repo` is a name under root, or a path (it holds a `/`, or is `.`) to a checkout or a worktree of one."""
    path = Path(repo).expanduser() if "/" in repo or repo in (".", "..") else root / repo
    code, output, _ = git(path, "rev-parse", "--show-toplevel") if path.is_dir() else (1, "", "")
    if code != 0:
        raise UserError(f"{path} is not a git checkout. Run: lm-sync, or name a path such as ./{Path(repo).name}")
    return Path(output)


def main_checkout(checkout: Path) -> Path:
    """The checkout a linked worktree belongs to. Its folder name is the repo's name; its siblings lie beside it."""
    return Path(must_git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent


def find_commit(checkout: Path, name: str) -> str:
    code, output, _ = git(checkout, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}")
    if code != 0:
        raise UserError(f"{checkout.name} has no commit or branch {name}. Run: git -C {shlex.quote(str(checkout))} branch --all")
    return output.splitlines()[-1]


def worktrees(checkout: Path) -> dict[Path, str]:
    """Every worktree that exists, the main checkout first, with its branch ("" when detached)."""
    found: dict[Path, str] = {}
    folder = checkout
    for line in must_git(checkout, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            folder = Path(line[len("worktree ") :])
            if folder.is_dir():
                found[folder] = ""
        elif line.startswith("branch refs/heads/") and folder in found:
            found[folder] = line[len("branch refs/heads/") :]
    return found


def has_uncommitted_files(checkout: Path) -> bool:
    return bool(must_git(checkout, "status", "--porcelain", "--untracked-files=no"))


def commit_of_working_files(checkout: Path, committed: str, scratch: Path) -> str:
    """A commit of every file git does not ignore, as it is on disk. Its index and objects are in `scratch`.

    A worktree kept inside the checkout is left out, and so is any untracked `.env*` file."""
    index = scratch / "index"
    environment = {
        "GIT_INDEX_FILE": str(index),
        **snapshot_objects(checkout, scratch),
        **{
            f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in (("NAME", "lm-remote-test"), ("EMAIL", "lm-remote-test@localhost"))
        },
    }
    current_index = Path(must_git(checkout, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    if current_index.exists():
        shutil.copyfile(current_index, index)
    nested = [tree.relative_to(checkout).as_posix() for tree in worktrees(checkout) if checkout in tree.parents]
    left_out = [":(exclude,glob)**/.env*", *(f":(exclude,literal){folder}" for folder in nested)]
    must_git(checkout, "-c", "core.fsmonitor=false", "add", "--all", "--", ".", *left_out, **environment)
    tree = must_git(checkout, "write-tree", **environment)
    return must_git(checkout, "commit-tree", tree, "-p", committed, "-m", "Uncommitted files sent by lm-remote-test", **environment)


def snapshot_objects(checkout: Path, scratch: Path) -> dict[str, str]:
    """The environment that makes git write new objects to `scratch` and still read the checkout's own."""
    objects = scratch / "objects"
    objects.mkdir(exist_ok=True)
    own = must_git(checkout, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    return {"GIT_OBJECT_DIRECTORY": str(objects), "GIT_ALTERNATE_OBJECT_DIRECTORIES": own}


def read_settings(checkout: Path, commit: str, **extra: str) -> Settings:
    values = dict(DEFAULT_SETTINGS)
    where = f"{SETTINGS_FILE} in {commit[:10]}"
    if must_git(checkout, "ls-tree", "--full-tree", "--name-only", commit, "--", SETTINGS_FILE, **extra):
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(must_git(checkout, "show", f"{commit}:{SETTINGS_FILE}", **extra))
        except configparser.Error as error:
            raise UserError(f"{where} does not parse: {' '.join(str(error).split())}. Fix it and commit") from error
        if parser.sections() != [SETTINGS_SECTION] or parser.defaults():
            raise UserError(f"{where} must hold one section, [{SETTINGS_SECTION}]. Fix it and commit")
        given = dict(parser[SETTINGS_SECTION])
        if unknown := sorted(set(given) - set(values)):
            raise UserError(f"{where} has an unknown key {unknown[0]}; the keys are {', '.join(values)}. Fix it and commit")
        values.update(given)
    for key in ("setup_command", "test_command"):
        if not values[key].strip():
            raise UserError(f"{where} has an empty {key}. Fix it and commit (`true` does nothing)")
    siblings = tuple(filter(None, re.split(r"[,\s]+", values["sibling_repos"])))
    for name in siblings:
        if not REPO_NAME.fullmatch(name):
            raise UserError(f"{where}: sibling_repos holds {name}, which is not a repo name. Fix it and commit")
    return Settings(siblings, values["setup_command"].strip(), values["test_command"].strip())


def choose_commits(arguments: argparse.Namespace, scratch: Path) -> tuple[list[Commit], Settings, list[str]]:
    """The tested repo first, then its siblings; how to run it; and the warnings to print."""
    checkout = find_checkout(arguments.repo, arguments.root.expanduser())
    main = main_checkout(checkout)
    if not REPO_NAME.fullmatch(main.name):
        raise UserError(f"the folder name {main.name} cannot name a repo on the worker. Rename the checkout")
    if arguments.include_uncommitted and arguments.commit != "HEAD":
        checkout = next((folder for folder, branch in worktrees(checkout).items() if branch == arguments.commit), None)
        if checkout is None:
            raise UserError(f"{arguments.commit} is not checked out, so it has no uncommitted files. Run it without --include-uncommitted")
    committed = find_commit(checkout, arguments.commit)
    tested, objects, warnings = committed, {}, []
    if arguments.include_uncommitted:
        tested, objects = commit_of_working_files(checkout, committed, scratch), snapshot_objects(checkout, scratch)
    elif committed == find_commit(checkout, "HEAD") and has_uncommitted_files(checkout):
        warnings.append(f"{main.name} has uncommitted files, which are not tested (--include-uncommitted sends them)")
    settings = read_settings(checkout, tested, **objects)
    commits = [Commit(main.name, checkout, tested, committed)]
    for name in settings.sibling_repos:
        sibling = main.parent / name
        if name == main.name or name in [commit.name for commit in commits]:
            raise UserError(f"{SETTINGS_FILE}: sibling_repos names {name} twice, or names the repo itself. Fix it and commit")
        if not (sibling / ".git").exists():
            raise UserError(f"{sibling} is not a checkout, and {main.name} is installed with it. Run: lm-sync")
        head = find_commit(sibling, "HEAD")
        commits.append(Commit(name, sibling, head, head))
        if has_uncommitted_files(sibling):
            warnings.append(f"{name} has uncommitted files; its last commit is used")
    return commits, settings, warnings


# --- the worker ------------------------------------------------------------------------------------


class Worker:
    """One SSH connection that runs the worker's half. Closing `process.stdin` tells it to stop and clean up."""

    def __init__(self, host: str, output: int) -> None:
        self.host = host
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.last_error = ""
        self._write_lock = threading.Lock()
        command = f"python3 -c {shlex.quote(WORKER_START)}"
        # A session of its own: Ctrl-C must reach this process only, which then waits for the worker to clean up.
        self.process = subprocess.Popen(
            ["ssh", *SSH_OPTIONS, "-T", host, command],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=clean_environment(),
            start_new_session=True,
        )
        self._readers = [threading.Thread(target=self._copy_output, args=(output,), daemon=True), threading.Thread(target=self._read_events, daemon=True)]
        for thread in (*self._readers, threading.Thread(target=self._show_signs_of_life, daemon=True)):
            thread.start()

    def send(self, data: bytes) -> None:
        with self._write_lock, contextlib.suppress(OSError, ValueError):  # the end of the events says it is gone
            self.process.stdin.write(data)
            self.process.stdin.flush()

    def send_message(self, message: dict[str, Any]) -> None:
        self.send(json.dumps(message).encode() + b"\n")

    def stop(self) -> None:
        with self._write_lock, contextlib.suppress(OSError):
            self.process.stdin.close()

    def _show_signs_of_life(self) -> None:
        while self.process.poll() is None:
            time.sleep(SIGN_OF_LIFE_SECONDS)
            self.send(b"\n")

    def _copy_output(self, output: int) -> None:
        wanted = True
        for block in iter(lambda: self.process.stdout.read1(65536), b""):
            while wanted and block:
                try:
                    block = block[os.write(output, block) :]
                except OSError:  # `| head` has read enough; the tests go on
                    wanted = False

    def _read_events(self) -> None:
        for line in self.process.stderr:
            try:
                event = json.loads(line)
                event["event"]
            except (ValueError, KeyError, TypeError):  # ssh's own words
                self.last_error = line.decode(errors="replace").strip() or self.last_error
                continue
            self.events.put(event)
        self._readers[0].join()  # the output of the tests comes before the news that the connection ended
        self.events.put({"event": "connection_ended"})

    def next_event(self, *names: str, timeout_seconds: float | None = None) -> dict[str, Any]:
        """The next event of these names. The end of the connection always counts as one."""
        while True:
            event = self.events.get(timeout=timeout_seconds)
            if event["event"] == "connection_ended":
                self.events.put(event)  # it stays ended for whoever asks next
                return event
            if event["event"] in names:
                return event


def push(commit: Commit, worker: str, run_id: str, scratch: Path) -> None:
    target = f"{worker}:{STATE_FOLDER}/git/{commit.name}.git"
    options = ["--quiet", "--no-verify", "--no-follow-tags", "--no-signed", "--recurse-submodules=no"]
    environment = {"GIT_SSH_COMMAND": shlex.join(["ssh", *SSH_OPTIONS])}
    if commit.tested != commit.committed:
        environment.update(snapshot_objects(commit.checkout, scratch))
    refspec = f"{commit.tested}:{RUN_REFS}/{run_id}/{commit.name}"
    command = ["git", "-C", str(commit.checkout), "-c", "core.hooksPath=/dev/null", "push", *options, target, refspec]
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=clean_environment(**environment),
        start_new_session=True,
    )
    try:
        _, error = process.communicate()
    except Interrupted:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait()
        raise
    if process.returncode != 0:
        lines = [line for line in error.decode(errors="replace").splitlines() if line.strip()] or ["no reason given"]
        raise UserError(f"cannot send {commit.name} to {worker}: {lines[0]}. Run: ssh {worker} git --version")


def run_on_worker(worker: Worker, commits: list[Commit], settings: Settings, run_id: str, scratch: Path, board: dict[str, Any]) -> None:
    """Fills the board's state, exit_code, log and crashed_runs_removed."""
    program = WORKER_PROGRAM.read_bytes()
    worker.send(f"{len(program)}\n".encode() + program)
    worker.send_message({"run_id": run_id, "repos": [commit.name for commit in commits]})
    event = worker.next_event("ready", "failed")
    if event["event"] == "failed":
        raise UserError(f"{worker.host} could not start the run: {event['reason']}. Run: ssh {worker.host} git --version")
    if event["event"] == "connection_ended":
        raise UserError(f"cannot run on {worker.host}: {worker.last_error or 'the connection ended'}. Run: ssh {worker.host} python3 --version")
    board.update(log=event["log"], crashed_runs_removed=event["crashed_runs_removed"])
    for commit in commits:
        push(commit, worker.host, run_id, scratch)
    sent = {commit.name: {"tested": commit.tested, "committed": commit.committed} for commit in commits}
    command = {"setup_command": settings.setup_command, "test_command": settings.test_command}
    worker.send_message({"start": {"repo": commits[0].name, "commits": sent, **command}})
    event = worker.next_event("tests_finished", "failed", "stopped")
    if event["event"] == "tests_finished":
        board.update(state="passed" if event["exit_code"] == 0 else "failed", exit_code=event["exit_code"])
        return
    if event["event"] == "connection_ended":
        raise UserError(f"the connection to {worker.host} was lost; the worker stops the run and cleans up by itself. Run lm-remote-test again")
    raise UserError(f"{worker.host} did not finish the run: {event['reason']}. Run: ssh {worker.host} cat {board['log']}")


def wait_for_clean_up(worker: Worker) -> str:
    """Returns a warning ("" when the worker said that everything is removed)."""
    worker.stop()
    try:
        event = worker.next_event("cleaned_up", timeout_seconds=CLEAN_UP_WAIT_SECONDS)
    except queue.Empty:
        event = {"event": "connection_ended"}
    if event["event"] == "cleaned_up" and not event["left_behind"]:
        return ""
    what = f"left behind: {event['left_behind']}" if event["event"] == "cleaned_up" else "the worker did not confirm that it cleaned up"
    return f"{what}; the next run removes what is left"


@contextlib.contextmanager
def signals_as_exceptions() -> Iterator[None]:
    def interrupt(signal_number: int, _frame: Any) -> None:
        raise Interrupted(signal_number)

    before = {number: signal.signal(number, interrupt) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


# --- command line ----------------------------------------------------------------------------------


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # usage errors exit 1 (guidelines/cli.md#output-and-errors)
        print(f"error: {message}. Run: lm-remote-test --help", file=sys.stderr)
        raise SystemExit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(
        prog="lm-remote-test",
        description="Run a repo's full test suite on another Mac over SSH. Streams the output and exits with the test command's exit code; "
        f"removes everything on the worker but a log. {SETTINGS_FILE} at the repo's root says how to install and test it.",
        epilog="example: lm-remote-test podlm my-branch",
    )
    parser.add_argument("repo", help="name of a checkout under --root, or a path to a checkout or worktree (`.` is this one)")
    parser.add_argument("commit", nargs="?", default="HEAD", help="branch, tag or commit to test, pushed to GitHub or not (default: the checkout's HEAD)")
    parser.add_argument("--include-uncommitted", action="store_true", help="also send the files you have not committed, untracked ones included")
    parser.add_argument("--worker", default=DEFAULT_WORKER, help=f"SSH host to run on (default {DEFAULT_WORKER}, defined in ~/.ssh/config)")
    parser.add_argument("--dry-run", action="store_true", help="print what would be sent and run; connect to nothing")
    parser.add_argument("--json", action="store_true", help="print the board as one JSON object; the test output goes to standard error")
    parser.add_argument("--root", type=Path, default=Path(DEFAULT_ROOT), help=f"folder that holds the checkouts (default {DEFAULT_ROOT})")
    return parser


def print_board(board: dict[str, Any], as_json: bool) -> None:
    if as_json:
        text = json.dumps(board)
    else:
        shown = {key: value for key, value in board.items() if value not in ([], {}, None)}
        lines = []
        for key, value in shown.items():
            if isinstance(value, dict):
                value = ", ".join(f"{name} {commit[:10]}" for name, commit in value.items())
            lines.append(f"{key.replace('_', ' ')}: {', '.join(value) if isinstance(value, list) else value}")
        text = "\n".join(lines)
    with contextlib.suppress(BrokenPipeError):
        print(text, flush=True)
        return
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)  # or Python complains about the closed pipe when it exits


def say(message: str) -> None:
    with contextlib.suppress(OSError):
        print(message, file=sys.stderr, flush=True)


def run(arguments: argparse.Namespace, scratch: Path) -> int:
    if not WORKER_HOST.fullmatch(arguments.worker):
        raise UserError("--worker needs an SSH host name. Run: lm-remote-test --help")
    commits, settings, warnings = choose_commits(arguments, scratch)
    board: dict[str, Any] = {
        "repo": commits[0].name,
        "commit": commits[0].committed,
        "includes_uncommitted": arguments.include_uncommitted,
        "sibling_commits": {commit.name: commit.tested for commit in commits[1:]},
        "worker": arguments.worker,
        "state": "would run",
        "exit_code": None,
    }
    for warning in warnings:
        say(f"warning: {warning}")
    if arguments.dry_run:
        board.update(setup_command=settings.setup_command, test_command=settings.test_command, next="lm-remote-test without --dry-run")
        print_board(board, arguments.json)
        return 0

    started = time.monotonic()
    run_id = f"{commits[0].name}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}"
    board.update(state="not finished", log=None, crashed_runs_removed=[])
    worker = Worker(arguments.worker, output=2 if arguments.json else 1)
    try:
        with contextlib.suppress(OSError):  # an idle Mac that falls asleep would drop the connection
            subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        run_on_worker(worker, commits, settings, run_id, scratch, board)
        board["warning"] = wait_for_clean_up(worker) or None
    except Interrupted:
        say(f"stopping the run on {arguments.worker}; interrupt again to leave without waiting")
        warning = wait_for_clean_up(worker)
        say(f"warning: {warning}" if warning else "stopped, and nothing is left on the worker")
        raise
    except UserError:
        if board["log"] and (warning := wait_for_clean_up(worker)):
            say(f"warning: {warning}")
        raise
    finally:
        worker.stop()
        with contextlib.suppress(subprocess.TimeoutExpired):
            worker.process.wait(timeout=5)
        worker.process.kill()
    board["duration_seconds"] = round(time.monotonic() - started)
    board["next"] = "nothing to do" if board["exit_code"] == 0 else f"fix the failing tests; the whole output: ssh {arguments.worker} cat {board['log']}"
    print_board(board, arguments.json)
    return int(board["exit_code"])


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        with signals_as_exceptions(), tempfile.TemporaryDirectory(prefix="lm-remote-test-") as scratch:
            return run(arguments, Path(scratch))
    except UserError as error:
        say(f"error: {error}")
        return 1
    except Interrupted as interrupted:
        return interrupted.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
