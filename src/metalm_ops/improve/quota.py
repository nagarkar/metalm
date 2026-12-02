"""The weekly Codex quota: read it without spending any, and pace bug hunts toward a target share.

The reading is account-wide, so the owner's own Codex work counts too: the more the owner uses, the less is hunted.
An unreadable quota stops hunting; it is never guessed.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

from metalm_ops.config import Config, Improve
from metalm_ops.improve import agents

WEEK_MIN = 7 * 24 * 60
HEAD_START = timedelta(days=1)  # a day's share is available at once, so the first slots of a week have work
TIMEOUT = 30.0
LAST_FILE = "quota.json"  # state_dir/improve/; the latest decision, for `improve status`


class QuotaError(Exception):
    """Codex did not report a usable weekly quota."""


@dataclass(frozen=True, slots=True)
class Reading:
    used: float  # percent of the weekly window, the owner's own use included
    resets: datetime
    window: timedelta


def _ask(binary: str, timeout: float = TIMEOUT) -> dict:
    """One `account/rateLimits/read` over Codex's app server: no model call, no tokens.
    The server exits when stdin closes, so stdin stays open until the answer arrives."""
    requests = (
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "metalm-ops", "version": "1"}}},
        {"method": "initialized"},
        {"id": 2, "method": "account/rateLimits/read"},
    )
    with subprocess.Popen(
        [binary, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True
    ) as child:

        def kill() -> None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        timer = threading.Timer(timeout, kill)
        timer.start()
        try:
            assert child.stdin is not None and child.stdout is not None
            child.stdin.write("".join(json.dumps(request) + "\n" for request in requests))
            child.stdin.flush()
            for line in child.stdout:
                message = json.loads(line)
                if message.get("id") == 2:
                    if "result" not in message:
                        raise QuotaError(f"Codex answered: {message.get('error')}")
                    return message["result"]
        finally:
            timer.cancel()
            kill()
    raise QuotaError(f"Codex gave no quota answer within {timeout:g} seconds")


def read(settings: Improve) -> Reading:
    """The weekly window from Codex's own report, whichever slot of the answer holds it."""
    try:
        limits = _ask(agents.codex_binary(settings))["rateLimits"]
        for window in (limits.get("primary"), limits.get("secondary")):
            if window and window.get("windowDurationMins") == WEEK_MIN:
                return Reading(float(window["usedPercent"]), datetime.fromtimestamp(window["resetsAt"]).astimezone(), timedelta(minutes=WEEK_MIN))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise QuotaError(f"Codex quota not readable: {error!r}") from error
    raise QuotaError("Codex reported no weekly window")


def allowance(target: float, reading: Reading, now: datetime) -> float:
    """Percent of the week that may be used by now: the target spread evenly over the window, one day ahead."""
    elapsed = now - (reading.resets - reading.window)
    return target * min(1.0, max(0.0, (elapsed + HEAD_START) / reading.window))


def decide(config: Config, now: datetime, *, record: bool = True) -> dict:
    """Whether one more hunt fits the pace, with the numbers behind it. `reason` is empty when it does."""
    settings = config.improve
    assert settings is not None
    target = settings.quota_target_percent
    board: dict = {"target": target, "used": None, "allowed": None, "resets": None, "at": now.isoformat(), "reason": ""}
    if not target:
        return {**board, "reason": "bug hunts are off: [improve] quota_target_percent is not set"}
    try:
        reading = read(settings)
        allowed = allowance(target, reading, now)
        board.update(used=reading.used, allowed=round(allowed, 1), resets=reading.resets.isoformat())
        if reading.used >= allowed:
            board["reason"] = f"on pace: {reading.used:g}% of the weekly Codex quota used, {allowed:.1f}% planned by now"
    except QuotaError as error:
        board["reason"] = str(error)
        board["error"] = True
    if record:
        folder = config.state_dir / "improve"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / LAST_FILE).write_text(json.dumps(board, indent=2))
    return board


def last(config: Config) -> dict | None:
    """The latest recorded decision, without asking Codex."""
    try:
        return json.loads((config.state_dir / "improve" / LAST_FILE).read_text())
    except (OSError, ValueError):
        return None
