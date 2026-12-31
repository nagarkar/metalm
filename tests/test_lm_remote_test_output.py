"""Remote command output must be captured before a run can report success."""

import errno
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("command", ["printf output", "printf output; sleep 1"])
def test_log_write_failure_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    worker = importlib.import_module("lm_remote_test_worker")
    worktree = tmp_path / "repo"
    worktree.mkdir()

    class FullLog:
        def write(self, block: bytes) -> int:
            if block.startswith(b"$ "):
                return len(block)
            raise OSError(errno.ENOSPC, "No space left on device")

    connection = SimpleNamespace(check=lambda: None)
    with pytest.raises(worker.Failed, match="cannot capture command output: .*No space left on device"):
        worker.run_command(command, worktree, FullLog(), connection)
