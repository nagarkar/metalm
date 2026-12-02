"""The jobs that follow the nightly backup: `[backup] then` in ops.toml, started one after another.

Each is a launch agent with no hour of its own. Starting them here, not at
their own times, leaves no gap in which a Mac with a short sleep timer falls
asleep again, and a night the Mac woke late still runs them in order. Every job
keeps its own log and its own failure banner; this module only says when one
could not be started or kept the rest waiting.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from metalm_ops import status
from metalm_ops.config import Config

START_S = 60  # a job launchd has not started by then did not start
LIMIT_S = 90 * 60  # the next job starts then, and the slow one is left running
POLL_S = 2.0


@dataclass(frozen=True, slots=True)
class Outcome:
    label: str
    ok: bool
    detail: str


def _state(label: str) -> tuple[bool, int, int] | None:
    """(running, how often launchd has run it, last exit code), or None when it is not loaded.

    A job just started is for a moment neither "running" nor "not running"
    (launchd says "xpcproxy" or "spawn scheduled"), with its run already
    counted; only "not running" means it has ended.
    """
    code, out = status._run(["/bin/launchctl", "print", f"gui/{os.getuid()}/{label}"])
    if code != 0:
        return None
    runs = re.search(r"^\s*runs = (\d+)", out, re.MULTILINE)
    last = re.search(r"^\s*last exit code = (-?\d+)", out, re.MULTILINE)
    state = re.search(r"^\s*state = (.+)$", out, re.MULTILINE)  # the first one: the agent's own
    return state is not None and state.group(1).strip() != "not running", int(runs.group(1)) if runs else 0, int(last.group(1)) if last else 0


def run(cfg: Config, *, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> list[Outcome]:
    """Start each job and wait for it before the next. Nothing follows the last one, so it is only started."""
    labels = cfg.backup.then
    return [_one(label, wait=label != labels[-1], sleep=sleep, clock=clock) for label in labels]


def _one(label: str, *, wait: bool, sleep: Callable[[float], None], clock: Callable[[], float]) -> Outcome:
    before = _state(label)
    if before is None:
        return Outcome(label, False, "not loaded")
    began = clock()
    if not before[0]:
        code, out = status._run(["/bin/launchctl", "kickstart", f"gui/{os.getuid()}/{label}"])
        if code != 0:
            return Outcome(label, False, f"launchd would not start it: {out.strip()[:120]}")
    started = before[0]
    while True:
        now = _state(label)
        if now is None:
            return Outcome(label, False, "unloaded while it ran") if started else Outcome(label, False, "not loaded")
        running, runs, last = now
        started = started or running or runs > before[1]
        if started and (not running or not wait):
            return Outcome(label, True, f"ended, exit {last}, after {clock() - began:.0f} s" if not running else "started")
        if not started and clock() - began > START_S:
            return Outcome(label, False, f"did not start within {START_S} s")
        if started and clock() - began > LIMIT_S:
            return Outcome(label, False, f"still running after {LIMIT_S // 60} min; the next job was started without waiting for it")
        sleep(POLL_S)
