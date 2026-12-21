"""Which Mac runs each repo's served apps, launch agents and scheduled tasks.

Two gitignored files in the main metalm checkout (~/.claude/metalm):

- `hosts.toml`: each repo's `primary` and `secondary` Mac, by short name. lm-sync carries it, so both Macs read the same file.
- `mac.toml`: this Mac's own short name (`name = "mini"`). Per Mac; lm-sync never carries it.

Rules:
- A repo's launch agents and Claude scheduled tasks run on its primary Mac only. The secondary is where work goes while the
  primary is off (a test run, a manual run); no scheduled job is ever installed there, so a job still runs on one Mac only.
  Why: owner, 2026-12-21: "These two repos use mac mini as the primary." and "Do we have a central location where we set
  the primary and secondary host for each repo work? This can be reused to decide where to install the job". (owner)
- Both files stay out of git and `hosts.toml` alone travels by lm-sync. Why: owner, 2026-12-21: "gitignore metalm/hosts.toml
  and mac.toml, but only hosts.toml should be part of lm-sync." (owner)
- A repo not named in `hosts.toml` takes its `[default]` row.
- The other Mac is always reached as the SSH host `lm-other-mac` (each Mac's ~/.ssh/config, the name lm-sync already uses),
  so the shared file holds no address.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CHECKOUT = Path("~/.claude/metalm")  # links to the main metalm checkout, as ops.toml's DEFAULT_PATH
HOSTS_FILE = "hosts.toml"
MAC_FILE = "mac.toml"
OTHER_MAC = "lm-other-mac"
NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")


class HostsError(Exception):
    """hosts.toml or mac.toml is wrong; the message names the file and key."""


@dataclass(frozen=True, slots=True)
class Placement:
    primary: str
    secondary: str = ""


@dataclass(frozen=True, slots=True)
class Hosts:
    macs: tuple[str, ...]
    default: Placement
    repos: dict[str, Placement] = field(default_factory=dict)
    this_mac: str = ""  # empty when mac.toml is missing

    def placement(self, repo: str) -> Placement:
        return self.repos.get(repo, self.default)

    def primary(self, repo: str) -> str:
        return self.placement(repo).primary

    def runs_here(self, repo: str) -> bool | None:
        """True when this Mac is the repo's primary; None when this Mac does not know its name."""
        return None if not self.this_mac else self.primary(repo) == self.this_mac


def _placement(where: str, row: object, macs: tuple[str, ...]) -> Placement:
    if not isinstance(row, dict):
        raise HostsError(f"{HOSTS_FILE}: {where} must be a table with primary and secondary")
    unknown = set(row) - {"primary", "secondary"}
    if unknown:
        raise HostsError(f"{HOSTS_FILE}: {where}: unknown key {sorted(unknown)[0]}")
    primary, secondary = row.get("primary", ""), row.get("secondary", "")
    if primary not in macs:
        raise HostsError(f"{HOSTS_FILE}: {where}.primary must be one of {', '.join(macs)}")
    if secondary and (secondary not in macs or secondary == primary):
        raise HostsError(f"{HOSTS_FILE}: {where}.secondary must be another of {', '.join(macs)}")
    return Placement(primary, secondary)


def parse(data: dict, this_mac: str = "") -> Hosts:
    """Validate a parsed hosts.toml."""
    unknown = set(data) - {"macs", "default", "repo"}
    if unknown:
        raise HostsError(f"{HOSTS_FILE}: unknown key {sorted(unknown)[0]}")
    macs = data.get("macs")
    if not isinstance(macs, list) or not macs or not all(isinstance(m, str) and NAME_RE.match(m) for m in macs):
        raise HostsError(f'{HOSTS_FILE}: macs must list short names, e.g. macs = ["imac", "mini"]')
    macs_t = tuple(macs)
    if "default" not in data:
        raise HostsError(f'{HOSTS_FILE}: [default] is required, e.g. primary = "{macs_t[0]}"')
    default = _placement("[default]", data["default"], macs_t)
    repos = data.get("repo", {})
    if not isinstance(repos, dict):
        raise HostsError(f"{HOSTS_FILE}: repo must be tables, [repo.<name>]")
    placed = {name: _placement(f"[repo.{name}]", row, macs_t) for name, row in repos.items()}
    if this_mac and this_mac not in macs_t:
        raise HostsError(f"{MAC_FILE}: name {this_mac!r} is not in {HOSTS_FILE} macs ({', '.join(macs_t)})")
    return Hosts(macs_t, default, placed, this_mac)


def this_mac_name(checkout: Path | None = None) -> str:
    """This Mac's short name from mac.toml, or "" when the file is missing."""
    path = (checkout or CHECKOUT).expanduser() / MAC_FILE
    if not path.exists():
        return ""
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise HostsError(f"{path}: {exc}") from exc
    name = data.get("name", "")
    if set(data) != {"name"} or not isinstance(name, str) or not NAME_RE.match(name):
        raise HostsError(f'{path}: expected one line, name = "<short name>"')
    return name


def load(checkout: Path | None = None) -> Hosts | None:
    """Read hosts.toml and mac.toml from the metalm checkout; None when hosts.toml does not exist."""
    folder = (checkout or CHECKOUT).expanduser()
    path = folder / HOSTS_FILE
    if not path.exists():
        return None
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise HostsError(f"{path}: {exc}") from exc
    return parse(data, this_mac_name(folder))
