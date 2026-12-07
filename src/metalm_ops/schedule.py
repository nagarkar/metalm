"""Launch agent plists for the nightly backup and the dashboard, rendered from package templates.

The templates hold placeholders, never the owner's label prefix or paths; the
owner installs the rendered copy (operations.md#launch-agents).
"""

from __future__ import annotations

import plistlib
from html import escape
from importlib import resources
from pathlib import Path
from shlex import quote

from metalm_ops.config import Config, Improve

CHECKOUT = Path(__file__).resolve().parents[2]
JOBS = ("backup", "serve", "improve")


def label(cfg: Config, job: str) -> str:
    return {"backup": cfg.backup_label, "serve": cfg.serve_label, "improve": cfg.improve_label}[job]


def render(cfg: Config, job: str, checkout: Path = CHECKOUT) -> str:
    text = resources.files("metalm_ops").joinpath("templates", f"{job}.plist").read_text()
    for key, value in {"@LABEL@": label(cfg, job), "@CHECKOUT@": str(checkout), "@LOGDIR@": str(cfg.state_dir / "logs")}.items():
        text = text.replace(key, escape(value, quote=False))
    if job == "improve":
        intervals = [{"Hour": int(slot[:2]), "Minute": int(slot[3:])} for slot in (cfg.improve or Improve()).slots]
        fragment = plistlib.dumps(intervals).decode().split('<plist version="1.0">', 1)[1].split("</plist>", 1)[0].strip()
        text = text.replace("@SLOTS@", fragment)
    return text


def installed_path(cfg: Config, job: str) -> Path:
    return Path("~/Library/LaunchAgents").expanduser() / f"{label(cfg, job)}.plist"


def install_command(cfg: Config, job: str) -> str:
    dest = quote(str(installed_path(cfg, job)))
    directory = quote(str(installed_path(cfg, job).parent))
    launcher = quote(str(CHECKOUT / "metalm-ops.sh"))  # rendered from the checkout the agent will run
    return (
        f"mkdir -p {quote(str(cfg.state_dir / 'logs'))} {directory} && {launcher} schedule print {job} > {dest}" f" && launchctl bootstrap gui/$(id -u) {dest}"
    )


def has_own_time(plist: Path) -> bool:
    """Whether an installed plist starts itself on a schedule."""
    if not plist.exists():
        return False
    with plist.open("rb") as fh:
        return not {"StartCalendarInterval", "StartInterval"}.isdisjoint(plistlib.load(fh))


def start_time(plist: Path) -> tuple[int, int] | None:
    """(hour, minute) from an installed plist's StartCalendarInterval, or None."""
    if not plist.exists():
        return None
    with plist.open("rb") as fh:
        when = plistlib.load(fh).get("StartCalendarInterval")
    if not isinstance(when, dict) or "Hour" not in when:
        return None
    return when["Hour"], when.get("Minute", 0)
