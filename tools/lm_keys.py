#!/usr/bin/env python3
"""lm-keys: test the Anthropic key in every *lm repo's .env, and replace it in all of them at once.

Without options it asks Anthropic about each key (a free call that lists models) and prints which files hold it, by its
last 4 characters. `--replace` puts one key in every file that has `ANTHROPIC_API_KEY`: a key already in some .env, also
one in a comment (`--ending LAST4`), or one typed at a hidden prompt. It is tested first, and nothing is written when
Anthropic does not accept it.

An organization key, which belongs to no single workspace, works only when each call names a workspace. Anthropic's SDK
and llmlm read that from `ANTHROPIC_CUSTOM_HEADERS=anthropic-workspace-id:<id>`, so the two names change together. The
workspace comes from `--workspace`, else from the files. The id is on https://platform.claude.com/settings/workspaces.

Looked at: the `.env` files git ignores in the main checkouts (`tools/lm_sync_other_mac.py` finds them), and the apps'
home folders. A worktree's own copy is left alone. The other Mac gets the key from `lm-sync`.

A key is never printed, logged or put on a command line, and goes to api.anthropic.com only. Each file is copied to
~/.local/state/metalm/env-backups before it changes. Standard library only, Python 3.9, as lm_sync.py.
"""

from __future__ import annotations

import argparse
import getpass
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import lm_sync_other_mac as envs
from lm_sync import DEFAULT_ROOT, NAME, Parser, plural

KEY = "ANTHROPIC_API_KEY"
HEADERS = "ANTHROPIC_CUSTOM_HEADERS"
WORKSPACE = re.compile(r"\s*anthropic-workspace-id\s*:\s*(\S+)\s*", re.IGNORECASE)
WORKSPACE_ID = re.compile(r"wrkspc_[A-Za-z0-9]+")
ANY_KEY = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")
URL = "https://api.anthropic.com/v1/models?limit=1"
BACKUPS = ".local/state/metalm/env-backups"
WORKS = "works"
TIMEOUT_S = 30


class KeysError(Exception):
    """One sentence for the owner, then what to run."""


@dataclass(frozen=True)
class EnvFile:
    """One .env that sets the key, and the workspace its calls name ("" for none)."""

    path: Path
    key: str
    workspace: str


def ending(key: str) -> str:
    return f"…{key[-4:]}"


def env_paths(root: Path, home: Path) -> list[Path]:
    """The .env files that are really used: in the main checkouts, and in the apps' home folders."""
    checkouts = sorted(p for p in root.iterdir() if NAME.search(p.name) and (p / ".git").is_dir())
    found = [c / entry for c in checkouts for entry in envs._ignored_files(c) if "worktrees" not in Path(entry).parts]
    found += [home / entry for entry in envs._home_files(home, [c.name for c in checkouts])]
    return [p for p in found if p.name.startswith(".env") or p.name.endswith(".env")]


def texts(root: Path, home: Path) -> dict[Path, str]:
    return {path: text for path in env_paths(root, home) if (text := envs._read(path)) is not None}


def env_files(found: dict[Path, str]) -> list[EnvFile]:
    rows = []
    for path, text in found.items():
        names = {name: envs.unquoted(raw) for name, (_, raw) in envs.assignments(text)[0].items()}
        if names.get(KEY):
            match = WORKSPACE.fullmatch(names.get(HEADERS, ""))
            rows.append(EnvFile(path, names[KEY], match[1] if match else ""))
    return rows


def ask(key: str, workspace: str) -> str:
    """WORKS, or why Anthropic does not accept the key. KeysError when Anthropic cannot be asked."""
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if workspace:
        headers["anthropic-workspace-id"] = workspace
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers=headers), timeout=TIMEOUT_S):
            return WORKS
    except urllib.error.HTTPError as error:
        try:
            said = str(json.loads(error.read())["error"]["message"])
        except (ValueError, KeyError, TypeError):
            said = ""
        if error.code in (400, 401, 403, 404):
            return f"not accepted: {said or error.code}"
        raise KeysError(f"Anthropic answered {error.code}, which says nothing about the key. Run: lm-keys again in a minute") from None
    except (OSError, ValueError) as error:
        reason = type(error).__name__ if isinstance(error, ValueError) else error  # a ValueError can quote the header
        raise KeysError(f"cannot reach api.anthropic.com: {reason}. Run: lm-keys again when online") from None


def check(files: list[EnvFile]) -> list[dict[str, Any]]:
    """One row per key and workspace: where it is, and what Anthropic says of it."""
    rows = []
    for key, workspace in sorted({(f.key, f.workspace) for f in files}, key=lambda pair: pair[0][-4:]):
        where = [str(f.path) for f in files if (f.key, f.workspace) == (key, workspace)]
        rows.append({"ending": ending(key), "workspace": workspace, "answer": ask(key, workspace), "files": where})
    return rows


def with_name(text: str, name: str, value: Optional[str]) -> str:
    """The .env with `name` set to `value`, in place where it is set; None takes the name out."""
    lines = text.split("\n")
    found = envs.assignments(text)[0].get(name)
    if found:
        lead = re.match(r"\s*(?:export\s+)?", lines[found[0]])
        lines[found[0] : found[0] + 1] = [] if value is None else [f"{lead[0] if lead else ''}{name}={value}"]
        return "\n".join(lines)
    if value is None:
        return text
    return text + ("\n" if text and not text.endswith("\n") else "") + f"{name}={value}\n"


def changed(text: str, key: str, workspace: str) -> str:
    """One file's new text. KeysError when its headers hold more than the workspace, which this does not edit."""
    header = envs.assignments(text)[0].get(HEADERS)
    if header and envs.unquoted(header[1]) and not WORKSPACE.fullmatch(envs.unquoted(header[1])):
        raise KeysError(f"{HEADERS} holds other headers")
    return with_name(with_name(text, KEY, key), HEADERS, f"anthropic-workspace-id:{workspace}" if workspace else None)


def known_key(found: dict[Path, str], last: str) -> str:
    """The one key in the files, comments included, that ends in `last`."""
    keys = {key for text in found.values() for key in ANY_KEY.findall(text) if key.endswith(last)}
    if len(keys) != 1:
        raise KeysError(f"{plural(len(keys), 'key')} in the .env files end in {last}. Run: lm-keys --replace, and paste the key at the prompt")
    return keys.pop()


def replace(found: dict[Path, str], key: str, workspace: str, home: Path, dry_run: bool) -> dict[str, Any]:
    """Test `key`, then put it in every file that sets one. The files that could not be changed are named, not skipped silently."""
    files = env_files(found)
    if not files:
        raise KeysError(f"no .env sets {KEY}. Run: lm-keys --help")
    tried = [workspace] if workspace else [*sorted({f.workspace for f in files if f.workspace}), ""]
    answers = {}
    for candidate in tried:
        answers[candidate] = ask(key, candidate)
        if answers[candidate] == WORKS:
            break
    else:
        raise KeysError(f"the key ending in {ending(key)} is {answers[tried[-1]]}. Nothing was written. Run: lm-keys --replace --workspace ID if it needs one")
    used = candidate
    backups = home / BACKUPS / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}"
    result: dict[str, Any] = {"ending": ending(key), "workspace": used, "changed": [], "same": [], "failed": {}, "backups": ""}
    for file in files:
        text = found[file.path]
        try:
            new = changed(text, key, used)
            if new == text:
                result["same"].append(str(file.path))
                continue
            if not dry_run:
                if envs._read(file.path) != text:
                    raise KeysError("it changed while lm-keys ran")
                copy = backups / str(file.path.relative_to(file.path.anchor)).replace("/", "__")
                backups.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copyfile(file.path, copy)
                copy.chmod(0o600)
                envs._write(file.path, new)
                result["backups"] = str(backups)
            result["changed"].append(str(file.path))
        except (KeysError, OSError) as error:
            result["failed"][str(file.path)] = str(error)
    return result


# --- command line --------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = Parser(
        prog="lm-keys",
        description="Test the Anthropic key in every *lm repo's .env (free), or replace it in all of them. Only the last 4 characters are shown.",
        epilog="example: lm-keys --replace --ending AbCd --dry-run",
    )
    p.add_argument("--replace", action="store_true", help="put one tested key in every .env that has one; asks for it at a hidden prompt")
    p.add_argument("--ending", metavar="LAST4", help="with --replace: use the key already in some .env (also in a comment) that ends like this")
    p.add_argument("--workspace", metavar="ID", default="", help="with --replace: the workspace an organization key names (default: the files' own)")
    p.add_argument("--dry-run", action="store_true", help="with --replace: test the key and print the files that would change; write nothing")
    p.add_argument("--json", action="store_true", help="print the result as one JSON object")
    p.add_argument("--root", type=Path, default=Path(DEFAULT_ROOT), help=f"folder that holds the checkouts (default {DEFAULT_ROOT})")
    return p


def check_board(rows: list[dict[str, Any]]) -> str:
    lines = []
    for row in rows:
        workspace = f", workspace {row['workspace']}" if row["workspace"] else ""
        lines += [f"{row['ending']}{workspace}: {row['answer']}", *(f"  {path}" for path in row["files"])]
    step = "nothing to do" if all(r["answer"] == WORKS for r in rows) else "lm-keys --replace"
    return "\n".join([*lines, f"next: {step}"])


def replace_board(result: dict[str, Any], dry_run: bool) -> str:
    would = "would change" if dry_run else "changed"
    lines = [f"{result['ending']} works" + (f" in workspace {result['workspace']}" if result["workspace"] else "")]
    lines += [f"  {would}: {path}" for path in result["changed"]]
    lines += [f"  already has it: {path}" for path in result["same"]]
    lines += [f"  ! not changed: {path}: {why}" for path, why in result["failed"].items()]
    if result["backups"]:
        lines.append(f"old files: {result['backups']}")
    if result["failed"]:
        step = "edit the files not changed by hand"
    elif not result["changed"]:
        step = "nothing to do"
    else:
        step = "the same without --dry-run" if dry_run else "restart the served apps of these repos, then lm-sync for the other Mac"
    return "\n".join([*lines, f"next: {step}"])


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    root, home = args.root.expanduser(), Path.home()
    try:
        if not root.is_dir():
            raise KeysError(f"{root} is not a folder. Run: lm-keys --root FOLDER")
        if not args.replace and (args.ending or args.workspace or args.dry_run):
            raise KeysError("--ending, --workspace and --dry-run go with --replace. Run: lm-keys --help")
        if args.ending is not None and len(args.ending) < 4:
            raise KeysError("--ending needs at least 4 characters. Run: lm-keys --help")
        if args.workspace and not WORKSPACE_ID.fullmatch(args.workspace):
            raise KeysError("a workspace id starts with wrkspc_. Run: open https://platform.claude.com/settings/workspaces")
        found = texts(root, home)
        if not args.replace:
            rows = check(env_files(found))
            print(json.dumps({"keys": rows}) if args.json else check_board(rows))
            return 0 if all(row["answer"] == WORKS for row in rows) else 1
        key = known_key(found, args.ending) if args.ending else getpass.getpass("Anthropic key (not shown): ").strip()
        if not ANY_KEY.fullmatch(key):
            raise KeysError("that is not an Anthropic API key, which starts with sk-ant-. Run: lm-keys --replace")
        result = replace(found, key, args.workspace, home, args.dry_run)
    except KeysError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps({**result, "dry_run": args.dry_run}) if args.json else replace_board(result, args.dry_run))
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
