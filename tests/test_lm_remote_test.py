"""lm-remote-test end to end, with a stand-in for `ssh` that runs the command in another home folder on this Mac.

Everything else is real: git pushes over the stand-in, the worker's program, its worktrees, locks and processes.
The stand-in gives the command the bare environment sshd gives, and writes its process id so a test can cut the line.
"""

from __future__ import annotations

import ast
import importlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

import pytest
from test_lm_sync import git

ROOT = Path(__file__).resolve().parents[1]
FAKE_SSH = """#!/usr/bin/env python3
import os, subprocess, sys, threading
arguments = sys.argv[1:]
while arguments[0].startswith("-"):
    arguments = arguments[2:] if arguments[0] == "-o" else arguments[1:]
host, command = arguments[0], " ".join(arguments[1:])
here = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(here + "/down"):
    sys.exit("ssh: connect to host " + host + " port 22: Connection refused")
if "receive-pack" in command and os.path.exists(here + "/push-fails"):
    sys.exit("ssh: lost while sending")
home = here + "/worker-home"
if "receive-pack" not in command:
    with open(here + "/connections", "a") as file:
        file.write(str(os.getpid()) + "\\n")
environment = {"HOME": home, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "SSH_CONNECTION": "x"}
# As with sshd, the remote command has pipes of its own: killing this process closes them and leaves the command alive.
pipe = subprocess.PIPE
remote = subprocess.Popen(["/bin/sh", "-c", command], cwd=home, env=environment, start_new_session=True, stdin=pipe, stdout=pipe, stderr=pipe)
def relay(source, target, close):
    while True:
        block = os.read(source, 65536)
        if not block:
            break
        try:
            while block:
                block = block[os.write(target, block):]
        except OSError:
            break
    if close:
        remote.stdin.close()
threading.Thread(target=relay, args=(0, remote.stdin.fileno(), True), daemon=True).start()
outputs = [threading.Thread(target=relay, args=pair) for pair in ((remote.stdout.fileno(), 1, False), (remote.stderr.fileno(), 2, False))]
for thread in outputs:
    thread.start()
for thread in outputs:
    thread.join()
sys.stdout.flush()
os._exit(remote.wait())
"""


class TwoMacs:
    """This Mac's checkouts, and the worker's home folder behind the stand-in for ssh."""

    def __init__(self, folder: Path) -> None:
        self.root, self.fake, self.home = folder / "repos", folder / "bin", folder / "bin/worker-home"
        self.root.mkdir()
        self.home.mkdir(parents=True)
        (self.fake / "ssh").write_text(FAKE_SSH)
        (self.fake / "ssh").chmod(0o755)
        self.state = self.home / ".local/state/metalm/remote-test"
        self.marks = folder / "marks"
        self.marks.mkdir()

    def repo(self, name: str, test: str, setup: str = "true", siblings: str = "") -> Path:
        path = self.root / name
        path.mkdir()
        git(path, "init", "--quiet", "--initial-branch=main")
        (path / "lm-remote-test.ini").write_text(f"[remote-test]\nsibling_repos = {siblings}\nsetup_command = {setup}\ntest_command = {test}\n")
        self.commit(path, "value.txt", "committed\n")
        return path

    def commit(self, path: Path, file: str, text: str) -> str:
        (path / file).write_text(text)
        git(path, "add", "-A")
        git(path, "commit", "--quiet", "-m", f"change {file}")
        return git(path, "rev-parse", "HEAD")

    def command(self, *arguments: str) -> tuple[list[str], dict[str, str]]:
        return [str(ROOT / "bin/lm-remote-test"), "--root", str(self.root), *arguments], {**os.environ, "PATH": f"{self.fake}:/usr/bin:{os.environ['PATH']}"}

    def run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        command, environment = self.command(*arguments)
        return subprocess.run(command, check=False, capture_output=True, text=True, env=environment, timeout=120)

    def start(self, *arguments: str) -> subprocess.Popen[str]:
        command, environment = self.command(*arguments)
        return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment, start_new_session=True)

    def left_on_worker(self) -> list[str]:
        """Run folders, temporary refs and worktrees still there."""
        left = [path.name for path in (self.state / "runs").iterdir()]
        for repository in (self.state / "git").iterdir():
            left += git(repository, "for-each-ref", "--format=%(refname)", "refs/remote-test").split()
            left += git(repository, "worktree", "list", "--porcelain").split("\n\n")[1:]
        return left

    def logs(self) -> list[str]:
        return [path.read_text() for path in sorted((self.state / "logs").iterdir())]

    def endless(self, mark: str) -> str:
        """A test command that says it started, leaves a child in the background, and never ends."""
        return f"sleep 600 & echo $! > {self.marks}/{mark}; echo running; wait"


def wait_until(condition: Callable[[], object], seconds: float = 40) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def alive(process_id: int) -> bool:
    done = subprocess.run(["ps", "-o", "stat=", "-p", str(process_id)], check=False, capture_output=True, text=True)
    return bool(done.stdout.strip()) and not done.stdout.startswith("Z")


def read_mark(path: Path) -> int:
    wait_until(lambda: path.exists() and path.read_text().strip())
    return int(path.read_text())


@pytest.fixture
def macs(tmp_path: Path) -> TwoMacs:
    return TwoMacs(tmp_path)


@pytest.mark.cuj(
    "The owner runs lm-remote-test on a branch that is not on GitHub: the worker Mac installs it beside its siblings, "
    "streams the tests back, and keeps only the log."
)
def test_an_unpushed_branch_is_tested_beside_its_sibling_and_only_the_log_stays(macs: TwoMacs) -> None:
    sibling = macs.repo("librarylm", "true")
    path = macs.repo("applm", "cat value.txt installed ../librarylm/value.txt", "cp ../librarylm/value.txt installed", "librarylm")
    git(path, "switch", "--quiet", "-c", "topic")
    tested = macs.commit(path, "value.txt", "from the branch\n")
    git(path, "switch", "--quiet", "main")
    before = (git(path, "for-each-ref"), git(path, "status", "--porcelain"), git(sibling, "for-each-ref"))

    result = macs.run("applm", "topic")
    assert result.returncode == 0, result.stderr
    assert "from the branch\ncommitted\ncommitted\n" in result.stdout and "state: passed" in result.stdout
    assert macs.left_on_worker() == []
    (log,) = macs.logs()
    assert "from the branch" in log and tested in log and "tests exited 0" in log
    assert (git(path, "for-each-ref"), git(path, "status", "--porcelain"), git(sibling, "for-each-ref")) == before


def test_the_exit_code_is_the_test_commands_own(macs: TwoMacs) -> None:
    macs.repo("applm", "echo two failed; exit 7")
    result = macs.run("applm", "--json")
    board = json.loads(result.stdout)
    assert result.returncode == 7 and (board["state"], board["exit_code"]) == ("failed", 7)
    assert "two failed" in result.stderr and board["log"] in board["next"]
    assert macs.left_on_worker() == []
    assert "two failed" in macs.logs()[0]


def test_a_failed_setup_runs_no_test_and_exits_one(macs: TwoMacs) -> None:
    macs.repo("applm", "echo tests ran", "echo no such package; exit 9")
    result = macs.run("applm")
    assert result.returncode == 1 and "no such package" in result.stdout and "tests ran" not in result.stdout
    assert "the setup command of applm exited 9" in result.stderr
    assert macs.left_on_worker() == []


def test_uncommitted_files_are_sent_only_with_the_flag_and_the_checkout_is_untouched(macs: TwoMacs) -> None:
    """Source: coding.md#security-and-secrets: an untracked .env file is never sent."""
    path = macs.repo("applm", "cat value.txt; ls -A")
    git(path, "worktree", "add", "--quiet", "-b", "other", str(path / ".claude/worktrees/other"))
    (path / "value.txt").write_text("changed\n")
    (path / "new.txt").write_text("new\n")
    (path / ".env.local").write_text("KEY=secret\n")

    def everything() -> dict[str, tuple[int, bytes]]:
        """Every byte, and every time of change but those of stored objects: git renews one when it hashes the same content again."""
        files = [file for file in sorted(path.rglob("*")) if file.is_file()]
        return {str(file): (0 if path / ".git/objects" in file.parents else file.stat().st_mtime_ns, file.read_bytes()) for file in files}

    before = everything()
    plain = macs.run("applm")
    assert "committed\n" in plain.stdout and "new.txt" not in plain.stdout
    assert "warning: applm has uncommitted files, which are not tested" in plain.stderr
    included = macs.run("applm", "--include-uncommitted")
    assert included.returncode == 0, included.stderr
    assert "changed\n" in included.stdout and "new.txt" in included.stdout and "includes uncommitted: True" in included.stdout
    assert ".env" not in included.stdout and ".claude" not in included.stdout
    assert everything() == before
    assert macs.left_on_worker() == []
    assert git(macs.state / "git/applm.git", "rev-parse", "refs/last-tested") == git(path, "rev-parse", "HEAD")


def test_a_branch_checked_out_nowhere_has_no_uncommitted_files(macs: TwoMacs) -> None:
    path = macs.repo("applm", "true")
    git(path, "branch", "topic")
    result = macs.run("applm", "topic", "--include-uncommitted")
    assert result.returncode == 1 and "topic is not checked out" in result.stderr


@pytest.mark.parametrize("signal_number", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupted_run_stops_the_tests_and_cleans_up_before_it_returns(macs: TwoMacs, signal_number: int) -> None:
    macs.repo("applm", macs.endless("child"))
    process = macs.start("applm")
    child = read_mark(macs.marks / "child")
    os.killpg(process.pid, signal_number)  # Ctrl-C goes to every process of the terminal's foreground group
    _, error = process.communicate(timeout=60)
    assert process.returncode == 128 + signal_number and "nothing is left on the worker" in error
    assert macs.left_on_worker() == [] and not alive(child)
    assert "stopped: the main Mac closed the connection" in macs.logs()[0]


def test_a_dropped_connection_fails_here_and_the_worker_cleans_up_alone(macs: TwoMacs) -> None:
    macs.repo("applm", macs.endless("child"))
    process = macs.start("applm")
    child = read_mark(macs.marks / "child")
    os.kill(int((macs.fake / "connections").read_text()), signal.SIGKILL)
    _, error = process.communicate(timeout=60)
    assert process.returncode == 1 and "error: the connection to lm-worker was lost" in error
    wait_until(lambda: not macs.left_on_worker())
    assert not alive(child)


def test_a_connection_that_goes_silent_without_closing_is_noticed(macs: TwoMacs) -> None:
    """A pulled cable closes nothing: the worker hears no sign of life. Its limit is shortened here by editing a copy."""
    state = macs.state
    program = (ROOT / "tools/lm_remote_test_worker.py").read_text()
    assert "SILENCE_LIMIT_SECONDS = 60\n" in program
    program = program.replace("SILENCE_LIMIT_SECONDS = 60\n", "SILENCE_LIMIT_SECONDS = 1\n")
    worker = subprocess.Popen(
        [sys.executable, "-c", program],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "HOME": str(macs.home)},
    )
    worker.stdin.write(json.dumps({"run_id": "applm-1", "repos": ["applm"]}) + "\n")
    worker.stdin.flush()
    give_up = threading.Timer(30, worker.kill)
    give_up.start()
    events = [json.loads(line) for line in worker.stderr]  # ends although standard input is still open
    give_up.cancel()
    assert [event["event"] for event in events] == ["ready", "stopped", "cleaned_up"]
    assert "nothing heard from the main Mac" in events[1]["reason"]
    assert macs.left_on_worker() == [] and (state / "logs/applm-1.log").exists()
    worker.stdin.close()
    worker.wait()


def test_the_next_start_clears_a_crashed_run_and_its_processes(macs: TwoMacs) -> None:
    macs.repo("applm", macs.endless("child"))
    macs.repo("otherlm", "echo fine")
    process = macs.start("applm")
    child = read_mark(macs.marks / "child")
    (run,) = (macs.state / "runs").iterdir()
    wait_until(lambda: (run / "command.json").exists())
    # The worker program holds the lock of the run; killing it outright is a crash.
    holder = subprocess.run(["/usr/sbin/lsof", "-t", str(run / "lock")], check=True, capture_output=True, text=True).stdout.split()
    assert len(holder) == 1, "a command inherited the lock"
    os.kill(int(holder[0]), signal.SIGKILL)
    process.communicate(timeout=60)
    assert process.returncode == 1 and run.name in macs.left_on_worker() and alive(child)

    result = macs.run("otherlm")
    assert result.returncode == 0 and f"crashed runs removed: {run.name}" in result.stdout
    assert macs.left_on_worker() == []
    wait_until(lambda: not alive(child))


def test_runs_at_the_same_time_do_not_meet(macs: TwoMacs) -> None:
    """Each run starts while the earlier ones test, and ends while the later ones do: neither may clear what is in use."""
    hold = f"touch {macs.marks}/$(cat value.txt); while [ ! -e {macs.marks}/go-$(cat value.txt) ]; do sleep 0.1; done"
    path = macs.repo("applm", f"cat value.txt; {hold}; git status --short; cat value.txt")
    processes = {}
    for name in ("one", "two", "three"):
        git(path, "switch", "--quiet", "-c", name, "main")
        macs.commit(path, "value.txt", f"{name}\n")
        processes[name] = macs.start("applm", name)
        wait_until((macs.marks / name).exists)
    running = len(processes)
    for name, process in processes.items():
        (macs.marks / f"go-{name}").touch()
        output, error = process.communicate(timeout=60)
        assert process.returncode == 0 and output.startswith(f"{name}\n{name}\n") and "crashed" not in output, error
        running -= 1
        assert len(macs.left_on_worker()) == 3 * running  # a folder, a ref and a worktree each


def test_a_run_that_finishes_meanwhile_neither_stops_a_start_nor_counts_as_crashed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    worker = importlib.import_module("lm_remote_test_worker")
    for name in ("git", "runs", "logs"):
        (tmp_path / name).mkdir()
    crashed, finishing = tmp_path / "runs" / "a-crashed", tmp_path / "runs" / "b-finishing"
    crashed.mkdir()
    finishing.mkdir()
    handle = worker.hold_run(finishing)
    finisher = threading.Thread(target=worker.remove_run, args=(tmp_path, finishing, handle))
    remove_folder = worker.remove_folder

    def remove_while_the_other_run_finishes(folder: Path) -> None:
        if folder == crashed:
            finisher.start()
            finisher.join(timeout=1)  # long enough to remove its folder, if nothing makes it wait
        remove_folder(folder)

    monkeypatch.setattr(worker, "remove_folder", remove_while_the_other_run_finishes)
    with worker.only_one_at_a_time(tmp_path):
        removed = worker.remove_crashed_runs(tmp_path)
    finisher.join(timeout=10)
    assert removed == ["a-crashed"]
    assert not finishing.exists() and not finisher.is_alive()


def test_files_a_test_made_read_only_are_removed_and_files_outside_keep_their_mode(macs: TwoMacs) -> None:
    outside = macs.marks / "outside"
    outside.mkdir(mode=0o500)
    macs.repo("applm", f"mkdir -p a/b && touch a/b/c && ln -s {outside} a/link && chmod 000 a/b && chmod 500 a")
    result = macs.run("applm")
    assert result.returncode == 0 and "warning" not in result.stdout, result.stdout
    assert macs.left_on_worker() == [] and outside.stat().st_mode & 0o777 == 0o500


def test_a_worker_out_of_reach_is_one_readable_line(macs: TwoMacs) -> None:
    macs.repo("applm", "true")
    (macs.fake / "down").touch()
    result = macs.run("applm")
    assert result.returncode == 1 and result.stdout == ""
    assert result.stderr == (
        "error: cannot run on lm-worker: ssh: connect to host lm-worker port 22: Connection refused. Run: ssh lm-worker python3 --version\n"
    )


def test_a_push_that_fails_leaves_nothing(macs: TwoMacs) -> None:
    macs.repo("applm", "true")
    (macs.fake / "push-fails").touch()
    result = macs.run("applm")
    assert result.returncode == 1 and "error: cannot send applm to lm-worker: ssh: lost while sending" in result.stderr
    assert macs.left_on_worker() == []


def test_a_reader_that_has_seen_enough_does_not_stop_the_tests(macs: TwoMacs) -> None:
    """Source: cli.md#output-and-errors: a pipe closed by `| head` is no error."""
    macs.repo("applm", f"for i in 1 2 3 4 5 6; do echo line; sleep 0.1; done; touch {macs.marks}/finished")
    process = macs.start("applm")
    assert process.stdout.readline() == "line\n"
    process.stdout.close()
    assert process.wait(timeout=60) == 0 and process.stderr.read() == ""
    assert (macs.marks / "finished").exists()


def test_dry_run_connects_to_nothing_and_shows_what_a_repo_without_settings_gets(macs: TwoMacs) -> None:
    path = macs.repo("applm", "true")
    git(path, "rm", "--quiet", "lm-remote-test.ini")
    git(path, "commit", "--quiet", "-m", "no settings")
    (macs.fake / "down").touch()
    result = macs.run("applm", "--dry-run", "--json")
    board = json.loads(result.stdout)
    assert result.returncode == 0 and board["state"] == "would run" and "next" in board
    assert (board["setup_command"], board["test_command"]) == ('python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"', ".venv/bin/pytest")
    assert not macs.state.exists()


def test_a_path_names_a_worktree_and_tests_its_own_commit(macs: TwoMacs) -> None:
    path = macs.repo("applm", "true")
    tree = macs.root.parent / "elsewhere"
    git(path, "worktree", "add", "--quiet", "-b", "topic", str(tree))
    tested = macs.commit(tree, "value.txt", "worktree\n")
    board = json.loads(macs.run(str(tree), "--dry-run", "--json").stdout)
    assert (board["repo"], board["commit"]) == ("applm", tested)


@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        ("[remote-test]\ntest_comand = x\n", "unknown key test_comand"),
        ("[other]\ntest_command = x\n", "must hold one section, [remote-test]"),
        ("[remote-test]\ntest_command =\n", "empty test_command"),
        ("[remote-test]\nsibling_repos = ../librarylm\n", "../librarylm, which is not a repo name"),
        ("[remote-test]\nsibling_repos = librarylm\n", "librarylm is not a checkout"),
        ("no section\n", "does not parse"),
    ],
)
def test_wrong_settings_are_named_before_anything_is_sent(macs: TwoMacs, settings: str, problem: str) -> None:
    path = macs.repo("applm", "true")
    macs.commit(path, "lm-remote-test.ini", settings)
    result = macs.run("applm")
    assert result.returncode == 1 and result.stderr.startswith("error: ") and problem in result.stderr, result.stderr
    assert not macs.state.exists()


def test_usage_errors_exit_one(macs: TwoMacs) -> None:
    """Source: cli.md#output-and-errors: exit 1 on any error, with `error:` and the fix."""
    macs.repo("applm", "true")
    for arguments in ((), ("applm", "--bogus"), ("nowherelm",), ("applm", "no-such-branch"), ("applm", "--worker=-oProxyCommand=x")):
        result = macs.run(*arguments)
        assert result.returncode == 1 and result.stderr.startswith("error: ") and "Run: " in result.stderr, result.stderr


def test_both_halves_parse_on_the_python_a_new_mac_has() -> None:
    for name in ("lm_remote_test.py", "lm_remote_test_worker.py"):
        ast.parse((ROOT / "tools" / name).read_text(), feature_version=(3, 9))
