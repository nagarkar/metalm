"""The half of lm-sync that levels two Macs: keys, sign-ins, gitignored config, and Claude's shared memory notes.

GitHub carries code. This carries what git must not, over SSH, so one `lm-sync` on either Mac is enough (owner). Both Macs
run this file: the one lm-sync runs on sends its source, so the other needs nothing installed, not even the same version.

What is carried, each as one item:
- one name in a `.env*` file that git ignores in a *lm checkout;
- one whole file: ignored `*.toml` at a checkout's root, `.config/*`, `client_secret*.json` and `*token*.json` in a checkout
  or in the app's home folder (`~/.authorlm/`), and `~/.config/<repo>/*.env`;
- one memory note labelled `scope: shared`, with its line in the index (the rules: "Memory" in the owner's global CLAUDE.md).

What stays per Mac: ports, page addresses, and folder, database and command paths. Two Macs' programs on one SQLite file
damage it, and an address names the Mac that serves it (guidelines/operations.md#two-macs). Also `ops.toml`, which marks the
live Mac, metalm's `mac.toml`, which names this Mac, and Claude's `settings.local.json`. metalm's `hosts.toml` (each repo's
primary Mac) is an ignored root `*.toml`, so it is carried like any other.

Which side wins: both Macs keep a fingerprint of every item as the last run left it. An item changed on one Mac since then is
carried to the other. One changed on both is left alone and named; `--take here|there` settles it. A key missing on one Mac
is put back, never taken as a deletion; a note removed on one Mac is removed on the other. Before a file is changed or
removed, a copy of it goes to ~/.local/state/metalm/sync-backups, on the Mac that held it.

Values go over SSH's own pipes and are never printed, logged, or put on a command line. Standard library only, Python 3.9.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

Item = dict  # {"value": str, "index": str}; index only for a note
STATE = ".local/state/metalm/lm-sync.json"
BACKUPS = ".local/state/metalm/sync-backups"
PROJECTS = ".claude/projects"
LIVE_MAC_MARKER = "ops.toml"
PER_MAC_FILES = (LIVE_MAC_MARKER, "mac.toml")  # metalm's per-Mac files: the live Mac's ops list, and this Mac's own name
MAX_BYTES = 1_000_000
ONE_SIDED = "carried on one Mac"  # nothing for --take to choose between
ASSIGNMENT = re.compile(r"\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*)")
PER_MAC_NAME = re.compile(r"(?:^|_)(?:PORT|HOST|WORKSPACE|HOME|DB|FOLDER|DIR|PATH|COMMAND|BIN|MANUSCRIPTS)$")
PER_MAC_VALUE = re.compile(
    r"^(?:~|/(?:Users|Volumes|opt|usr|tmp|private|Applications|Library|var|bin))(?:/|$)|\.ts\.net\b|\blocalhost\b|\b127\.0\.0\.1\b|\.local\b"
)
PER_MAC_TEXT = re.compile(r"/Users/|/Volumes/|\.ts\.net\b")
NOT_REAL_ENV = re.compile(r"\.(?:example|sample|template|bak|orig)(?:$|\.)")
SHARED = re.compile(r"^\s+scope:\s*[\"']?shared[\"']?\s*$", re.MULTILINE)
SHORT_LIVED = ("token", "access_token", "id_token", "expiry", "expires_at", "expires_in")


# --- what one Mac holds --------------------------------------------------------------------------


def _git(path: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(
        ["git", "-C", str(path), *args], check=False, capture_output=True, text=True, errors="replace", env={**env, "GIT_OPTIONAL_LOCKS": "0"}
    )


def unquoted(raw: str) -> str:
    raw = raw.strip()
    return raw[1:-1] if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in "\"'" else raw


def assignments(text: str) -> tuple[dict[str, tuple[int, str]], list[str]]:
    """{name: (line number, raw value)} of a .env file, the last one winning, and the names whose value spans lines."""
    found: dict[str, tuple[int, str]] = {}
    spanning: list[str] = []
    closing = ""
    for number, line in enumerate(text.split("\n")):
        if closing:
            closing = "" if closing in line else closing
            continue
        match = ASSIGNMENT.match(line)
        if not match:
            continue
        name, raw = match[1], match[2].strip()
        if raw[:1] in ('"', "'") and raw.count(raw[0]) == 1:
            closing = raw[0]
            spanning.append(name)
            found.pop(name, None)
        else:
            found[name] = (number, raw)
    return found, spanning


def _read(path: Path) -> Optional[str]:
    """A small text file's content. None for a link (its target has its own place), a big file or a binary one."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        return None
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None


def _ignored_files(checkout: Path) -> list[str]:
    """Paths git ignores in a checkout that this command looks at."""
    done = _git(checkout, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
    wanted = []
    for entry in filter(None, done.stdout.split("\0")):
        path = Path(entry)
        if path.name == ".config" and entry.endswith("/"):
            wanted += [str(p.relative_to(checkout)) for p in sorted((checkout / path).rglob("*")) if p.is_file()]
        elif path.name == ".env" or path.name.startswith(".env."):
            if not NOT_REAL_ENV.search(path.name) and not entry.endswith("/"):
                wanted.append(entry)
        elif re.fullmatch(r"client_secret.*\.json|.*token.*\.json", path.name) or (path.suffix == ".toml" and "/" not in entry):
            wanted.append(entry)
    return [entry for entry in wanted if not Path(entry).name.startswith(PER_MAC_FILES)]


def _home_files(home: Path, names: list[str]) -> list[str]:
    """Sign-ins an app keeps in its own home folder. authorllm's app is authorlm, so every ~/.*lm folder counts."""
    found = [p for folder in home.glob(".*lm") for pattern in ("client_secret*.json", "*token.json", ".env") for p in folder.glob(pattern)]
    found += [p for name in names for p in (home / ".config" / name).glob("*.env")]
    return sorted(str(p.relative_to(home)) for p in found)


def encoded(path: Path) -> str:
    """The name Claude Code gives a folder under ~/.claude/projects."""
    return re.sub(r"[^A-Za-z0-9-]", "-", str(path))


def _index_lines(text: str) -> dict[str, str]:
    return {match[1]: line for line in text.split("\n") if line.startswith("- ") and (match := re.search(r"\]\(([^)/]+\.md)\)", line))}


def is_shared(text: str) -> bool:
    parts = text.split("\n---", 1)
    return len(parts) == 2 and parts[0].startswith("---") and bool(SHARED.search(parts[0]))


def _inventory_notes(home: Path, root: str, items: dict[str, Item], kept: dict[str, str]) -> list[str]:
    """Add notes to items or kept and return project suffixes whose memory index is readable."""
    prefix = encoded(home / root)
    folders = []
    for folder in sorted((home / PROJECTS).glob(f"{prefix}*/memory")):
        project = folder.parent.name[len(prefix) :]
        if (project and not project.startswith("-")) or "--claude-worktrees-" in project:
            continue
        index = _read(folder / "MEMORY.md")
        if index is not None:
            folders.append(project)
        lines = _index_lines(index or "")
        for note in sorted(folder.glob("*.md")):
            text = _read(note)
            if note.name == "MEMORY.md" or text is None:
                continue
            key = f"note:{project}/{note.name}"
            if is_shared(text):
                items[key] = {"value": text, "index": lines.get(note.name, "")}
            else:
                kept[key] = "this Mac only"
    return folders


def inventory(home: Path, root: str) -> dict[str, Any]:
    """Every item on this Mac, and what stays here with the reason. `root` is the checkouts' folder, relative to home."""
    base = home / root
    checkouts = sorted(p.name for p in base.iterdir() if re.search(r"lm$", p.name, re.IGNORECASE) and (p / ".git").is_dir()) if base.is_dir() else []
    items: dict[str, Item] = {}
    kept: dict[str, str] = {}
    with ThreadPoolExecutor(8) as pool:
        ignored = list(pool.map(lambda name: _ignored_files(base / name), checkouts))
    files = [f"{root}/{name}/{entry}" for name, entries in zip(checkouts, ignored) for entry in entries] + _home_files(home, checkouts)
    for rel in files:
        text = _read(home / rel)
        if text is None:
            kept[rel] = "not a plain text file"
        elif Path(rel).name.startswith(".env") or rel.endswith(".env"):
            found, spanning = assignments(text)
            kept.update({f"{rel}#{name}": "its value spans several lines" for name in spanning})
            for name, (_, raw) in found.items():
                value = unquoted(raw)
                if PER_MAC_NAME.search(name) or PER_MAC_VALUE.search(value):
                    kept[f"{rel}#{name}"] = "per Mac"
                elif value:
                    items[f"{rel}#{name}"] = {"value": raw}
        elif PER_MAC_TEXT.search(text):
            kept[rel] = "per Mac"
        else:
            items[rel] = {"value": text}

    folders = _inventory_notes(home, root, items, kept)
    try:
        state = json.loads((home / STATE).read_text())
    except (OSError, ValueError):
        state = {}
    return {"checkouts": checkouts, "items": items, "kept": kept, "note_folders": folders, "state": state}


# --- changing one Mac ----------------------------------------------------------------------------


def compared(key: str, item: Optional[Item]) -> Optional[str]:
    """What makes two copies of an item the same. A sign-in's access token is renewed hourly by each Mac and does not count."""
    if item is None:
        return None
    if key.startswith("note:"):
        return item["value"] + "\0" + item["index"]
    if "#" in key:
        return unquoted(item["value"])
    if key.endswith(".json"):
        try:
            data = json.loads(item["value"])
        except ValueError:
            return item["value"]
        if isinstance(data, dict) and data.get("refresh_token"):
            return json.dumps({k: v for k, v in data.items() if k not in SHORT_LIVED}, sort_keys=True)
    return item["value"]


def fingerprint(salt: str, key: str, item: Optional[Item]) -> Optional[str]:
    text = compared(key, item)
    return None if text is None else hmac.new(salt.encode(), f"{key}\0{text}".encode(), hashlib.sha256).hexdigest()


def _write(path: Path, text: str) -> None:
    """Replace a file in one step. A new one is for the owner's eyes only; an existing one keeps its mode."""
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{secrets.token_hex(4)}.lm-sync")
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(text.encode())
        os.chmod(partial, mode)
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def _with_index_line(text: str, name: str, line: str) -> str:
    """The index with `line` as this note's only line, under ## Shared; no line at all when `line` is empty."""
    lines = text.rstrip("\n").split("\n") if text.strip() else ["# Memory index", "", "## Shared", ""]
    own = [i for i, old in enumerate(lines) if old.startswith("- ") and f"]({name})" in old]
    headings = [i for i, old in enumerate(lines) if old.startswith("## ")]
    if line and "## Shared" not in lines:
        at = headings[0] if headings else len(lines)
        lines[at:at] = ["## Shared", "", line, ""]
        own = [i if i < at else i + 4 for i in own]
        return "\n".join(old for i, old in enumerate(lines) if i not in own).rstrip("\n") + "\n"
    if line:
        start = lines.index("## Shared")
        end = next((i for i in headings if i > start), len(lines))
        if own and start < own[0] < end:
            lines[own[0]] = line
            own = own[1:]
        else:
            at = max([i for i in range(start, end) if lines[i].startswith("- ")], default=start + 1) + 1
            lines[at:at] = [line] if at <= len(lines) else ["", line]
            own = [i if i < at else i + 1 for i in own]
    return "\n".join(old for i, old in enumerate(lines) if i not in own).rstrip("\n") + "\n"


class Changer:
    """Carries out what the plan says on one Mac. Anything that changed since the plan was made is left alone."""

    def __init__(self, home: Path, root: str) -> None:
        self.home, self.root = home, root
        self.backup = home / BACKUPS / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        self.saved: set[Path] = set()

    def save(self, path: Path) -> None:
        if path in self.saved or not path.exists():
            return
        target = self.backup / path.relative_to(self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        (self.home / BACKUPS).chmod(0o700)
        shutil.copy2(path, target)
        target.chmod(0o600)
        self.saved.add(path)

    def path(self, key: str) -> Path:
        """Where an item lives. The other Mac names it, so it may only be a place this command itself looks at."""
        if key.startswith("note:"):
            project, _, name = key[len("note:") :].partition("/")
            if not re.fullmatch(r"(-[A-Za-z0-9-]*)?", project) or not re.fullmatch(r"[^/\0]+\.md", name) or name == "MEMORY.md":
                raise ValueError("not a place lm-sync writes")
            return self.home / PROJECTS / (encoded(self.home / self.root) + project) / "memory" / name
        rel = key.partition("#")[0]
        parts = Path(rel).parts
        in_checkout = rel.startswith(f"{self.root}/")
        if ".." in parts or Path(rel).is_absolute() or not (in_checkout or re.match(r"\.(?:[A-Za-z0-9-]*lm|config/[A-Za-z0-9._-]+)/[^/]+$", rel)):
            raise ValueError("not a place lm-sync writes")
        path = self.home / rel
        if in_checkout:
            checkout = self.home / self.root / Path(rel).relative_to(self.root).parts[0]
            if not (checkout / ".git").is_dir():
                raise ValueError("no checkout there")
            if _git(checkout, "check-ignore", "-q", str(path)).returncode != 0:
                raise ValueError("git does not ignore it there; add it to .gitignore first")
        if path.is_symlink() or any(p.is_symlink() for p in path.parents if self.home in p.parents):
            raise ValueError("a link is in the way")
        return path

    def current(self, key: str, path: Path) -> Optional[Item]:
        text = _read(path)
        if text is None:
            return None
        if key.startswith("note:"):
            return {"value": text, "index": _index_lines(_read(path.with_name("MEMORY.md")) or "").get(path.name, "")}
        if "#" in key:
            found = assignments(text)[0].get(key.partition("#")[2])
            return {"value": found[1]} if found and unquoted(found[1]) else None
        return {"value": text}

    def change(self, key: str, new: Optional[Item], expected: Optional[Item]) -> None:
        path = self.path(key)
        if compared(key, self.current(key, path)) != compared(key, expected):
            raise ValueError("it changed while lm-sync ran; run lm-sync again")
        self.save(path)
        if key.startswith("note:"):
            index = path.with_name("MEMORY.md")
            self.save(index)
            if new is None:
                path.unlink()
            else:
                _write(path, new["value"])
            if index.exists() or (new and new["index"]):
                _write(index, _with_index_line(_read(index) or "", path.name, new["index"] if new else ""))
        elif new is None:
            raise ValueError("a key is never removed")
        elif "#" in key:
            name = key.partition("#")[2]
            text = _read(path) or ""
            lines = text.split("\n")
            found = assignments(text)[0].get(name)
            if found:
                lines[found[0]] = lines[found[0]].partition("=")[0] + "=" + new["value"]
                _write(path, "\n".join(lines))
            else:
                _write(path, text + ("\n" if text and not text.endswith("\n") else "") + f"{name}={new['value']}\n")
        else:
            _write(path, new["value"])


def apply(home: Path, root: str, changes: list[dict[str, Any]], state: dict[str, Any]) -> dict[str, str]:
    """Make the changes, then keep the fingerprints. Returns what could not be changed, with the reason."""
    changer, failed = Changer(home, root), {}
    for change in changes:
        try:
            changer.change(change["key"], change["new"], change["expected"])
        except (OSError, ValueError) as error:
            failed[change["key"]] = getattr(error, "strerror", None) or str(error)
    if state:
        _write(home / STATE, json.dumps({**state, "items": {k: v for k, v in state["items"].items() if k not in failed}}))
    return failed


# --- deciding ------------------------------------------------------------------------------------


def _keep_blocked(key: str, here: dict[str, Any], there: dict[str, Any], settle: dict[str, str]) -> bool:
    """Keep excluded items in place, recording reasons that need the owner's attention."""
    blocked = here["kept"].get(key) or there["kept"].get(key)
    if not blocked:
        return False
    if blocked != "per Mac":
        settle[key] = f"{ONE_SIDED}; on the other: {blocked}"
    return True


def plan(here: dict[str, Any], there: dict[str, Any], takes: dict[str, str]) -> dict[str, Any]:
    """What to change on each Mac, what the owner must settle, and the fingerprints both keep."""
    mine, yours = here["state"], there["state"]
    salt = mine.get("salt") if mine.get("salt") and mine.get("salt") == yours.get("salt") else ""
    # A fingerprint only one Mac remembers is from a run that did not finish, so it says nothing.
    base = {k: v for k, v in mine["items"].items() if yours["items"].get(k) == v} if salt else {}
    salt = salt or secrets.token_hex(16)
    result: dict[str, Any] = {"here": [], "there": [], "settle": {}, "state": {"salt": salt, "items": {}}, "known": set()}

    def carry(side: str, key: str, new: Optional[Item], expected: Optional[Item]) -> None:
        result[side].append({"key": key, "new": new, "expected": expected})
        if new is not None:
            result["state"]["items"][key] = fingerprint(salt, key, new)

    def carry_missing(key: str, a: Optional[Item], b: Optional[Item], before: Optional[str]) -> None:
        """Record a copy, deletion or conflict for an item present on only one Mac."""
        present, side, empty = (b, "here", here) if a is None else (a, "there", there)
        if not key.startswith("note:"):
            rel = key.partition("#")[0]
            checkout = next((c for c in here["checkouts"] + there["checkouts"] if f"/{c}/" in rel), None)
            if not checkout or checkout in empty["checkouts"]:
                carry(side, key, present, None)
        elif before is None or key[len("note:") :].partition("/")[0] not in empty["note_folders"]:
            carry(side, key, present, None)
        elif before == fingerprint(salt, key, present):
            carry("there" if side == "here" else "here", key, None, present)
        else:
            result["settle"][key] = "changed on one Mac, removed on the other"

    for key in sorted(set(here["items"]) | set(there["items"])):
        a, b = here["items"].get(key), there["items"].get(key)
        result["known"].add(key)
        if _keep_blocked(key, here, there, result["settle"]):
            continue
        if compared(key, a) == compared(key, b):
            result["state"]["items"][key] = fingerprint(salt, key, a)
            continue
        before, take = base.get(key), takes.get(key)
        if take:
            new, side, old = (a, "there", b) if take == "here" else (b, "here", a)
            if new is None and not key.startswith("note:"):
                result["settle"][key] = f"it is not {'on this Mac' if take == 'here' else 'on the other Mac'}, and a key is never removed"
            else:
                carry(side, key, new, old)
        elif a is None or b is None:
            carry_missing(key, a, b, before)
        elif before is not None and before == fingerprint(salt, key, b):
            carry("there", key, a, b)
        elif before is not None and before == fingerprint(salt, key, a):
            carry("here", key, b, a)
        else:
            result["settle"][key] = "different on the two Macs"
        if key in result["settle"] and before:
            result["state"]["items"][key] = before
    return result


# --- talking to the other Mac --------------------------------------------------------------------


# The program and the request arrive on standard input: nothing on a command line, nothing left there.
START = (
    "import json,sys,types\n"
    "r=json.loads(sys.stdin.buffer.read())\n"
    "for n,s in r['modules'].items():\n"
    " m=sys.modules[n]=types.ModuleType(n);m.__file__=n;exec(compile(s,n+'.py','exec'),m.__dict__)\n"
    "print(json.dumps(sys.modules['lm_sync_other_mac'].answer(r)))"
)
SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4")


class OtherMacError(RuntimeError):
    """The other Mac could not be asked. The message is one line and holds no value."""


def answer(request: dict[str, Any]) -> dict[str, Any]:
    home = Path.home()
    if request["do"] == "apply":
        return {"failed": apply(home, request["root"], request["changes"], request["state"])}
    import lm_sync

    found = inventory(home, request["root"])

    def unfinished(name: str) -> list[str]:
        try:
            return lm_sync.only_here(home / request["root"] / name)
        except lm_sync.InspectionError as error:
            return [f"cannot inspect local work: {error}"]

    with ThreadPoolExecutor(8) as pool:
        work = dict(zip(found["checkouts"], pool.map(unfinished, found["checkouts"])))
    return {**found, "unfinished": {name: lines for name, lines in work.items() if lines}}


def ask(host: str, request: dict[str, Any]) -> dict[str, Any]:
    folder = Path(__file__).resolve().parent
    modules = {name: (folder / f"{name}.py").read_text() for name in ("lm_sync_other_mac", "lm_sync")}  # in the order they import each other
    command = [*SSH, "--", host, f"python3 -B -c {shlex.quote(START)}"]
    try:
        done = subprocess.run(command, check=False, capture_output=True, text=True, input=json.dumps({"modules": modules, **request}), timeout=600)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OtherMacError(f"ssh {host}: {type(error).__name__}") from None
    if done.returncode != 0:
        lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
        raise OtherMacError(lines[-1] if lines else f"ssh {host} exited {done.returncode}")
    try:
        return json.loads(done.stdout[done.stdout.index("{") :])
    except ValueError:
        raise OtherMacError("its answer was not readable") from None


def title(key: str, root: str) -> str:
    """An item by a name the owner knows: `podlm/.env AUPHONIC_API_KEY`, `podlm note shorts-whole-words`."""
    if key.startswith("note:"):
        project, _, name = key[len("note:") :].partition("/")
        return f"{project[1:] or Path(root).name} note {name[:-3]}"
    rel, _, name = key.partition("#")
    rel = rel[len(root) + 1 :] if rel.startswith(f"{root}/") else f"~/{rel}"
    return f"{rel} {name}".strip()


def level(host: str, root: Path, takes: dict[str, str], dry_run: bool) -> dict[str, Any]:
    """Compare the two Macs and carry what changed. Every key in the answer is safe to print."""
    home = Path.home()
    try:
        rel = str(root.resolve().relative_to(home.resolve()))
    except ValueError:
        raise OtherMacError(f"{root} is not in the home folder, so it has no counterpart there") from None
    here, there = inventory(home, rel), ask(host, {"do": "inventory", "root": rel})
    decided = plan(here, there, takes)
    unknown = sorted(key for key in takes if key not in decided["known"])
    if unknown:
        raise OtherMacError(f"--take names nothing lm-sync carries: {unknown[0]}")
    failed: dict[str, str] = {}
    if not dry_run:
        # The other Mac first: if it cannot be reached now, this one is left as it was.
        if decided["there"] or there["state"] != decided["state"]:
            failed.update(
                {f"there {k}": v for k, v in ask(host, {"do": "apply", "root": rel, "changes": decided["there"], "state": decided["state"]})["failed"].items()}
            )
        failed.update({f"here {k}": v for k, v in apply(home, rel, decided["here"], decided["state"]).items()})

    def rows(side: str) -> list[dict[str, Any]]:
        done = [c for c in decided[side] if f"{side} {c['key']}" not in failed]
        return [
            {"id": c["key"], "title": title(c["key"], rel), "what": "removed" if c["new"] is None else "added" if c["expected"] is None else "changed"}
            for c in done
        ]

    return {
        "host": host,
        "copied_here": rows("here"),
        "copied_there": rows("there"),
        "to_settle": [{"id": k, "title": title(k, rel), "why": v, "take": not v.startswith(ONE_SIDED)} for k, v in sorted(decided["settle"].items())],
        "failed": [
            {"id": k.partition(" ")[2], "side": k.partition(" ")[0], "title": title(k.partition(" ")[2], rel), "why": v} for k, v in sorted(failed.items())
        ],
        "kept_per_mac": sorted({*here["kept"], *there["kept"]}),
        "unfinished_there": there["unfinished"],
    }
