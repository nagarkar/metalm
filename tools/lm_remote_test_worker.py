"""The half of lm-remote-test that runs on the worker Mac. Nothing is installed there: tools/lm_remote_test.py
sends this file's text over SSH at the start of every run, so both halves are always the same version.

Everything it writes is under STATE_FOLDER in the worker's home folder:

- `git/<repo>.git`: a bare copy of each repo, filled by `git push` from the main Mac. It is kept between runs so
  the next push sends only new commits; `refs/last-tested` is the one ref a run leaves in it.
- `runs/<run id>/<repo>`: the temporary worktrees, the tested repo beside its siblings, so `../llmlm` in an
  install command means the same as on the main Mac. Removed at the end of the run.
- `runs/<run id>/lock`: locked while the run's process lives. The system drops the lock when the process dies in
  any way, so a run folder nobody holds is a crashed run, and the next start removes it.
- `logs/<run id>.log`: the output, kept LOG_KEEP_DAYS days.

Environments are not kept between runs. Each run installs into its own worktree, so a changed dependency cannot
meet an old environment; pip's own download cache makes the install short.

Conversation, one JSON object per line. Standard input: the request, then {"start": ...} once the pushes are done,
then empty lines as a sign of life. Its end, or SILENCE_LIMIT_SECONDS without a line, means the main Mac is gone, and
the run stops and cleans up. Standard output: the output of the commands, untouched. Standard error: events.
Standard library only, Python 3.9.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import queue
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterator

STATE_FOLDER = ".local/state/metalm/remote-test"  # in the home folder; tools/lm_remote_test.py pushes to it
RUN_REFS = "refs/remote-test"  # <RUN_REFS>/<run id>/<repo> holds the pushed commit while a run needs it
SILENCE_LIMIT_SECONDS = 60
STOP_GRACE_SECONDS = 10  # between asking the test command to end and killing it
LOG_KEEP_DAYS = 30
# SSH starts commands with the system's PATH only, without Homebrew's python3.12 and node.
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin")


class Stopped(Exception):
    """The run was told to end early: the main Mac is gone, or this process got a signal."""


class Failed(Exception):
    """The tests could not be run. The message says why."""


def send_event(name: str, **values: Any) -> None:
    with contextlib.suppress(OSError):
        os.write(2, (json.dumps({"event": name, **values}) + "\n").encode())


def git(*arguments: str) -> str:
    """Runs git without the hooks of this Mac's owner, and returns its output."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    command = ["git", "-c", "core.hooksPath=/dev/null", *arguments]
    done = subprocess.run(command, check=False, capture_output=True, text=True, errors="replace", env=environment, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise Failed(f"git {arguments[2] if arguments[0] == '-C' else arguments[0]} on the worker: {done.stderr.strip()}")
    return done.stdout


# --- the main Mac's side of the conversation -------------------------------------------------------


class Connection:
    """Reads standard input on its own thread, so a dropped connection is noticed while a command runs."""

    def __init__(self) -> None:
        self.messages: queue.Queue[dict[str, Any]] = queue.Queue()
        self.stop_reason = ""
        self.last_heard = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in iter(sys.stdin.buffer.readline, b""):
            self.last_heard = time.monotonic()
            if line.strip():
                self.messages.put(json.loads(line))
        self.stop_reason = self.stop_reason or "the main Mac closed the connection"

    def stop(self, signal_number: int, _frame: Any) -> None:
        self.stop_reason = self.stop_reason or f"the worker process got signal {signal_number}"

    def check(self) -> None:
        if not self.stop_reason and time.monotonic() - self.last_heard > SILENCE_LIMIT_SECONDS:
            self.stop_reason = f"nothing heard from the main Mac for {SILENCE_LIMIT_SECONDS} seconds"
        if self.stop_reason:
            raise Stopped(self.stop_reason)

    def next_message(self) -> dict[str, Any]:
        while True:
            self.check()
            with contextlib.suppress(queue.Empty):
                return self.messages.get(timeout=0.2)


# --- runs, their locks and what they leave behind --------------------------------------------------


@contextlib.contextmanager
def only_one_at_a_time(state: Path) -> Iterator[None]:
    """Held while runs are registered or removed and while git's list of worktrees changes; never while tests run."""
    with (state / "lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def hold_run(folder: Path) -> Any:
    """The run's open lock file, or None when a live process holds it."""
    handle = (folder / "lock").open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def remove_folder(folder: Path) -> None:
    """Also removes folders a test made read-only. Never changes a permission outside `folder`."""

    def unlock_and_retry(function: Any, path: str, _error: Any) -> None:
        for locked in (os.path.dirname(path), path):
            with contextlib.suppress(OSError):
                if Path(locked).is_relative_to(folder) and stat.S_ISDIR(os.lstat(locked).st_mode):
                    os.chmod(locked, 0o700)
        with contextlib.suppress(OSError):
            if function in (os.unlink, os.rmdir):
                function(path)
            else:  # the folder could not be listed
                shutil.rmtree(path, ignore_errors=True)

    for _attempt in range(3):  # a process that was just killed can still be finishing a write
        shutil.rmtree(folder, onerror=unlock_and_retry)
        if not folder.exists():
            return
        time.sleep(0.5)


def remove_run_refs(state: Path, live_run_ids: set[str]) -> None:
    """Drops every temporary ref, and git's record of every worktree, that belongs to no live run."""
    for repository in (state / "git").glob("*.git"):
        for ref in git("-C", str(repository), "for-each-ref", "--format=%(refname)", RUN_REFS).split():
            if ref.split("/")[2] not in live_run_ids:
                git("-C", str(repository), "update-ref", "-d", ref)
        git("-C", str(repository), "worktree", "prune", "--expire=now")


def process_start(process_id: int) -> str:
    """When the process started ("" when there is none): tells it from a later one that got the same number."""
    environment = {**os.environ, "LC_ALL": "C"}
    done = subprocess.run(["ps", "-o", "lstart=", "-p", str(process_id)], check=False, capture_output=True, text=True, env=environment)
    return done.stdout.strip()


def stop_command_of_crashed_run(folder: Path) -> None:
    with contextlib.suppress(OSError, ValueError, KeyError):
        command = json.loads((folder / "command.json").read_text())
        if command["started"] and process_start(command["process_id"]) == command["started"]:
            os.killpg(command["process_id"], signal.SIGKILL)


def remove_crashed_runs(state: Path) -> list[str]:
    """Call inside only_one_at_a_time. Returns the ids of the runs it removed."""
    removed, live = [], set()
    for folder in sorted(path for path in (state / "runs").iterdir() if path.is_dir()):
        handle = hold_run(folder)
        if handle is None:
            live.add(folder.name)
            continue
        with handle:
            stop_command_of_crashed_run(folder)
            remove_folder(folder)
        removed.append(folder.name)
    remove_run_refs(state, live)
    return removed


def remove_old_logs(state: Path) -> None:
    for log in (state / "logs").glob("*.log"):
        if time.time() - log.stat().st_mtime > LOG_KEEP_DAYS * 86400:
            log.unlink()


def remove_run(state: Path, folder: Path, handle: Any) -> str:
    """Removes a finished run. Returns what is left ("" when nothing is); the next start tries that again.

    The folder goes inside only_one_at_a_time and before its lock is released, so a start that is looking for crashed
    runs sees this one as live or not at all."""
    try:
        with only_one_at_a_time(state):
            remove_folder(folder)
            handle.close()
            live = {other.name for other in (state / "runs").iterdir() if other.name != folder.name}
            remove_run_refs(state, live)
    except (Failed, OSError) as error:
        return str(error)
    return str(folder) if folder.exists() else ""


# --- running the commands --------------------------------------------------------------------------


def command_environment() -> dict[str, str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "SSH_"))}
    path = [os.path.expanduser(folder) for folder in EXTRA_PATH] + environment.get("PATH", os.defpath).split(os.pathsep)
    # Unbuffered: Python holds back output that goes to a pipe, and this output is watched as it comes.
    return {"LANG": "en_US.UTF-8", **environment, "PATH": os.pathsep.join(dict.fromkeys(path)), "PYTHONUNBUFFERED": "1"}


def copy_output(source: Any, log: Any) -> None:
    """Log first: it must be complete even when nobody is left to read the stream."""
    connected = True
    for block in iter(lambda: source.read1(65536), b""):
        log.write(block)
        while connected and block:
            try:
                block = block[os.write(1, block) :]
            except OSError:
                connected = False


def signal_group(process_id: int, signal_number: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS: PermissionError when only zombies are left
        os.killpg(process_id, signal_number)


def run_command(command: str, worktree: Path, log: Any, connection: Connection) -> int:
    """Runs one shell command in a process group of its own and returns its exit code. Nothing of the group survives."""
    connection.check()
    log.write(f"$ {command}\n".encode())
    process = subprocess.Popen(
        ["/bin/bash", "-ec", command],
        cwd=worktree,
        env=command_environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    output_errors: queue.Queue[OSError] = queue.Queue()

    def copy() -> None:
        try:
            copy_output(process.stdout, log)
        except OSError as error:
            output_errors.put(error)

    copier = threading.Thread(target=copy, daemon=True)
    copier.start()
    try:
        (worktree.parent / "command.json").write_text(json.dumps({"process_id": process.pid, "started": process_start(process.pid)}))
        while True:
            if not output_errors.empty():
                raise Failed(f"cannot capture command output: {output_errors.get_nowait()}")
            with contextlib.suppress(subprocess.TimeoutExpired):
                code = process.wait(timeout=0.2)
                break
            connection.check()
    except Stopped:
        signal_group(process.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=STOP_GRACE_SECONDS)
        raise
    finally:
        signal_group(process.pid, signal.SIGKILL)  # what the command left running in the background
        process.wait()
        copier.join(timeout=STOP_GRACE_SECONDS)
    if not output_errors.empty():
        raise Failed(f"cannot capture command output: {output_errors.get_nowait()}")
    return code if code >= 0 else 128 - code  # as a shell reports a command ended by a signal


def add_worktrees(state: Path, folder: Path, commits: dict[str, dict[str, str]]) -> None:
    with only_one_at_a_time(state):
        for name, commit in commits.items():
            repository = str(state / "git" / f"{name}.git")
            git("-C", repository, "worktree", "add", "--quiet", "--detach", str(folder / name), commit["tested"])
            git("-C", repository, "update-ref", "refs/last-tested", commit["committed"])


def run_tests(state: Path, folder: Path, log: Any, connection: Connection, start: dict[str, Any]) -> int:
    name, worktree = start["repo"], folder / start["repo"]
    add_worktrees(state, folder, start["commits"])
    for commit_name, commit in start["commits"].items():
        log.write(f"{commit_name} {commit['tested']}\n".encode())
    send_event("setup_started")
    code = run_command(start["setup_command"], worktree, log, connection)
    if code != 0:
        raise Failed(f"the setup command of {name} exited {code}, so no test ran")
    send_event("tests_started")
    return run_command(start["test_command"], worktree, log, connection)


def main() -> int:
    request = json.loads(sys.stdin.buffer.readline())
    connection = Connection()
    for signal_number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signal_number, connection.stop)
    # Keeps the Mac awake for exactly as long as this process lives; changes no setting.
    with contextlib.suppress(OSError):
        subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    state = Path.home() / STATE_FOLDER
    for name in ("git", "runs", "logs"):
        (state / name).mkdir(parents=True, exist_ok=True)
    folder = state / "runs" / request["run_id"]
    log_path = state / "logs" / f"{request['run_id']}.log"
    with only_one_at_a_time(state):
        crashed_runs = remove_crashed_runs(state)
        remove_old_logs(state)
        folder.mkdir()
        handle = hold_run(folder)
        for name in request["repos"]:
            repository = state / "git" / f"{name}.git"
            if not (repository / "HEAD").exists():
                git("init", "--quiet", "--bare", "--template=", str(repository))
    try:
        with log_path.open("ab", buffering=0) as log:
            try:
                send_event("ready", crashed_runs_removed=crashed_runs, log=f"~/{STATE_FOLDER}/logs/{log_path.name}")
                code = run_tests(state, folder, log, connection, connection.next_message()["start"])
                log.write(f"tests exited {code}\n".encode())
                send_event("tests_finished", exit_code=code)
            except Stopped as stopped:
                log.write(f"stopped: {stopped}\n".encode())
                send_event("stopped", reason=str(stopped))
            except (Failed, OSError) as error:
                log.write(f"failed: {error}\n".encode())
                send_event("failed", reason=str(error))
    finally:
        send_event("cleaned_up", left_behind=remove_run(state, folder, handle))
    return 0


if __name__ == "__main__":
    exit_code = 1
    try:
        exit_code = main()
    except Exception as error:  # the main Mac prints it: there is no other place to see it
        send_event("failed", reason=f"{type(error).__name__}: {error}")
    # Not sys.exit: that would wait for the thread that still reads standard input.
    os._exit(exit_code)
