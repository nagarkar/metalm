#!/usr/bin/env python3
"""superlm-loops: the one open-loops list, written by sessions, jobs and apps in any *lm repo (guidelines/open-loops.md).

    superlm-loops add --repo R --key K --kind session|waiting --title T [--do D] [--link URL] [--session ID] [--ping]
    superlm-loops close --repo R --key K [--reason done|drop|cleared] [--by writer|owner]
    superlm-loops list [--repo R] [--all] [--json]
    superlm-loops doctor [--json]

The store is one SQLite file, ~/.local/state/superlm/loops.db, on the Mac that holds it (the mini). A Mac whose settings
file names a store host runs the same command there over ssh instead (`ssh HOST .local/bin/superlm-loops --here ...`):

    # ~/.config/superlm/loops.ini, per Mac, outside git; lm-sync does not carry it
    [loops]
    store_host = lm-other-mac

No file, or no `store_host`, means this Mac holds the store. The host is an ssh alias from ~/.ssh/config, so no
address is in git (operations.md#two-macs).

(owner) A write never fails its caller: `add` and `close` exit 0 once their arguments parse. A write that cannot be
made (the store host unreachable, the database locked or broken) is logged to ~/.local/state/superlm/loops.log and
queued in ~/.local/state/superlm/loops-outbox.jsonl; every later call sends the queue first, oldest first, and stops at
the first one that still fails. `doctor` exits 1 while the queue holds anything. Reads (`list`, `doctor`) do fail,
with exit 1, since nobody waits on them.

(owner) Unique (repo, key). Adding an open key updates its fields; adding a closed key changes nothing, so an item the
owner closed never reopens. A new event takes a new key.

Standard library only, Python 3.9, as lm_sync.py.
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATE = Path(".local/state/superlm")
DB_NAME = "loops.db"
OUTBOX_NAME = "loops-outbox.jsonl"
LOG_NAME = "loops.log"
SETTINGS = Path(".config/superlm/loops.ini")
REMOTE_COMMAND = ".local/bin/superlm-loops"  # relative to the remote home, where ssh starts
SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
SSH_TIMEOUT_S = 30
KINDS = ("session", "waiting")
REASONS = ("done", "drop", "cleared")
CLOSERS = ("writer", "owner")
WRITES = ("add", "close")

SCHEMA = """
CREATE TABLE IF NOT EXISTS loops (
    id INTEGER PRIMARY KEY,
    repo TEXT NOT NULL,
    key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('session', 'waiting')),
    title TEXT NOT NULL,
    do TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    session TEXT NOT NULL DEFAULT '',
    ping INTEGER NOT NULL DEFAULT 0,
    opened TEXT NOT NULL,
    updated TEXT NOT NULL,
    closed TEXT,
    closed_by TEXT,
    reason TEXT,
    UNIQUE (repo, key)
);
CREATE INDEX IF NOT EXISTS loops_open ON loops (closed, repo);
"""
FIELDS = ("repo", "key", "kind", "title", "do", "link", "session", "ping", "opened", "updated", "closed", "closed_by", "reason")


HERE = False  # set by --here: the store is this Mac, whatever the settings say


class StoreError(Exception):
    """A write or read that could not reach or use the store."""


def home() -> Path:
    return Path(os.environ.get("HOME", str(Path.home())))


def state() -> Path:
    return home() / STATE


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def store_host() -> str:
    """The ssh alias of the Mac holding the store, or '' when it is this Mac."""
    if HERE:
        return ""
    parser = configparser.ConfigParser()
    try:
        parser.read(home() / SETTINGS)
    except configparser.Error as problem:
        log(f"settings unreadable, using this Mac's store: {problem}")
        return ""
    return parser.get("loops", "store_host", fallback="").strip()


def log(message: str) -> None:
    print(f"superlm-loops: {message}", file=sys.stderr)
    try:
        state().mkdir(parents=True, exist_ok=True)
        with open(state() / LOG_NAME, "a") as file:
            file.write(f"{now()} {message}\n")
    except OSError:
        pass


# --- the store, on the Mac that holds it ---


def connect() -> sqlite3.Connection:
    try:
        state().mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(state() / DB_NAME), timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        return db
    except (sqlite3.Error, OSError) as problem:
        raise StoreError(f"store {state() / DB_NAME}: {problem}") from problem


def add_here(args: dict[str, Any]) -> str:
    db = connect()
    try:
        with db:
            row = db.execute("SELECT closed FROM loops WHERE repo = ? AND key = ?", (args["repo"], args["key"])).fetchone()
            stamp = now()
            fields = {name: args.get(name) or "" for name in ("kind", "title", "do", "link", "session")}
            fields["ping"] = 1 if args.get("ping") else 0
            if row is None:
                db.execute(
                    "INSERT INTO loops (repo, key, kind, title, do, link, session, ping, opened, updated)" " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (args["repo"], args["key"], *fields.values(), stamp, stamp),
                )
                return f"added: {args['repo']} {args['key']}"
            if row["closed"]:
                return f"unchanged: {args['repo']} {args['key']} was closed {row['closed']}; a new event takes a new key"
            fields.pop("ping")  # --ping pings only when the item is first added: an update stays silent
            db.execute(
                "UPDATE loops SET kind = ?, title = ?, do = ?, link = ?, session = ?, updated = ? WHERE repo = ? AND key = ?",
                (*fields.values(), stamp, args["repo"], args["key"]),
            )
            return f"updated: {args['repo']} {args['key']}"
    except sqlite3.Error as problem:
        raise StoreError(f"store {state() / DB_NAME}: {problem}") from problem
    finally:
        db.close()


def close_here(args: dict[str, Any]) -> str:
    db = connect()
    try:
        with db:
            row = db.execute("SELECT closed FROM loops WHERE repo = ? AND key = ?", (args["repo"], args["key"])).fetchone()
            if row is None:
                return f"unchanged: no item {args['repo']} {args['key']}"
            if row["closed"]:
                return f"unchanged: {args['repo']} {args['key']} was closed {row['closed']}"
            stamp = now()
            db.execute(
                "UPDATE loops SET closed = ?, closed_by = ?, reason = ?, updated = ? WHERE repo = ? AND key = ?",
                (stamp, args.get("by") or "writer", args.get("reason") or "done", stamp, args["repo"], args["key"]),
            )
            return f"closed: {args['repo']} {args['key']} ({args.get('reason') or 'done'})"
    except sqlite3.Error as problem:
        raise StoreError(f"store {state() / DB_NAME}: {problem}") from problem
    finally:
        db.close()


def items_here(repo: str, include_closed: bool) -> list[dict[str, Any]]:
    db = connect()
    try:
        query = f"SELECT {', '.join(FIELDS)} FROM loops WHERE 1 = 1"
        values: list[str] = []
        if not include_closed:
            query += " AND closed IS NULL"
        if repo:
            query += " AND repo = ?"
            values.append(repo)
        rows = db.execute(query + " ORDER BY opened, id", values).fetchall()
        return [{**dict(row), "ping": bool(row["ping"])} for row in rows]
    except sqlite3.Error as problem:
        raise StoreError(f"store {state() / DB_NAME}: {problem}") from problem
    finally:
        db.close()


# --- reaching the store from either Mac ---


def remote(host: str, argv: list[str]) -> subprocess.CompletedProcess[str]:
    command = " ".join(shlex.quote(part) for part in [REMOTE_COMMAND, "--here", *argv])
    try:
        done = subprocess.run(
            ["ssh", *SSH_OPTIONS, host, command],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=SSH_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as problem:
        raise StoreError(f"ssh {host}: {problem}") from problem
    if done.returncode != 0:
        reason = done.stderr.strip().splitlines()[-1] if done.stderr.strip() else f"exit {done.returncode}"
        raise StoreError(f"ssh {host}: {reason}")
    return done


def write(argv: list[str]) -> str:
    """Make one add or close, here or on the store host; raises StoreError when it could not be made."""
    host = store_host()
    if host:
        return remote(host, argv).stdout.strip()
    args = vars(parser().parse_args(argv))
    return add_here(args) if args["verb"] == "add" else close_here(args)


def outbox() -> Path:
    return state() / OUTBOX_NAME


def queued() -> list[dict[str, Any]]:
    try:
        lines = outbox().read_text().splitlines()
    except FileNotFoundError:
        return []
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            log(f"outbox line kept but unreadable: {line[:80]}")
            entries.append({"argv": None, "raw": line})
    return entries


def save_outbox(entries: list[dict[str, Any]]) -> None:
    if not entries:
        outbox().unlink(missing_ok=True)
        return
    state().mkdir(parents=True, exist_ok=True)
    temporary = outbox().with_suffix(".tmp")
    temporary.write_text("".join((entry["raw"] if entry.get("argv") is None else json.dumps(entry)) + "\n" for entry in entries))
    temporary.replace(outbox())


def enqueue(argv: list[str], reason: str) -> None:
    log(f"queued in {outbox()}: {reason}")
    try:
        state().mkdir(parents=True, exist_ok=True)
        with open(outbox(), "a") as file:
            file.write(json.dumps({"argv": argv, "queued": now(), "reason": reason}) + "\n")
    except OSError as problem:
        log(f"could not queue either, the write is lost: {problem}; it was: {' '.join(argv)}")


def flush() -> None:
    """Send what the outbox holds, oldest first; stop at the first write that still cannot be made."""
    entries = queued()
    while entries and entries[0].get("argv") is not None:
        try:
            write(entries[0]["argv"])
        except StoreError:
            break
        entries.pop(0)
    try:
        save_outbox(entries)
    except OSError as problem:
        log(f"outbox not rewritten: {problem}")


# --- the verbs ---


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="superlm-loops", description="The open-loops list: what waits on the owner (guidelines/open-loops.md).")
    p.add_argument("--here", action="store_true", help=argparse.SUPPRESS)  # the store is this Mac, whatever the settings say
    verbs = p.add_subparsers(dest="verb", required=True)
    add = verbs.add_parser("add", help="add an item, or update an open one; a closed key is left unchanged")
    add.add_argument("--repo", required=True)
    add.add_argument("--key", required=True, help="names the event, not a state: prospect-42-reply-<message id>")
    add.add_argument("--kind", required=True, choices=KINDS)
    add.add_argument("--title", required=True, help="stored at Slack later: nothing secret")
    add.add_argument("--do", default="", help="what the owner should do")
    add.add_argument("--link", default="", help="opens the thing: a page, a PR, a session id")
    add.add_argument("--session", default="", help="the Claude session id, when a session writes it")
    add.add_argument("--ping", action="store_true", help="post to the owner's phone at once (Slack, metalm #185)")
    close = verbs.add_parser("close", help="close an open item")
    close.add_argument("--repo", required=True)
    close.add_argument("--key", required=True)
    close.add_argument("--reason", default="done", choices=REASONS)
    close.add_argument("--by", default="writer", choices=CLOSERS, help="writer (default) or owner")
    listing = verbs.add_parser("list", help="open items, oldest first")
    listing.add_argument("--repo", default="")
    listing.add_argument("--all", action="store_true", help="closed items too")
    listing.add_argument("--json", action="store_true")
    doctor = verbs.add_parser("doctor", help="where the store is, whether it answers, what waits in the outbox")
    doctor.add_argument("--json", action="store_true")
    return p


def age(stamp: str) -> str:
    try:
        seconds = time.time() - datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return "?"
    days = int(seconds // 86400)
    return f"{days}d" if days else f"{int(seconds // 3600)}h"


def lines(items: list[dict[str, Any]]) -> list[str]:
    if not items:
        return ["no open items"]
    out = []
    for item in items:
        state_word = f"closed {item['reason']}" if item["closed"] else item["kind"]
        out.append(f"{item['repo']}  {item['key']}  [{state_word}, {age(item['opened'])}]  {item['title']}")
        out += [f"    {label}: {item[name]}" for label, name in (("do", "do"), ("link", "link")) if item[name]]
    return out


def doctor_report() -> dict[str, Any]:
    host = store_host()
    report: dict[str, Any] = {
        "store": f"{host}:~/{STATE / DB_NAME}" if host else str(state() / DB_NAME),
        "store_host": host,
        "settings": str(home() / SETTINGS),
        "outbox": str(outbox()),
        "queued": len(queued()),
    }
    try:
        if host:
            report["remote"] = json.loads(remote(host, ["doctor", "--json"]).stdout)
            report["open"] = report["remote"].get("open")
        else:
            report["open"] = len(items_here("", False))
        report["reachable"] = True
    except (StoreError, json.JSONDecodeError) as problem:
        report["reachable"] = False
        report["error"] = str(problem)
    return report


def doctor_lines(report: dict[str, Any]) -> list[str]:
    where = f"on {report['store_host']} over ssh ({report['settings']})" if report["store_host"] else f"on this Mac (no store_host in {report['settings']})"
    out = [f"store: {report['store']}, {where}"]
    if report["reachable"]:
        out.append(f"ok: the store answers; {report['open']} open items")
    else:
        out.append(f"error: the store does not answer: {report['error']}. Run: ssh {report['store_host'] or 'localhost'} true, or check the file")
    if report["queued"]:
        out.append(f"error: {report['queued']} writes wait in {report['outbox']}; the next call that reaches the store sends them")
    else:
        out.append("ok: outbox empty")
    return out


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser().parse_args(argv)
    if args.here:
        global HERE
        HERE = True
        argv = [part for part in argv if part != "--here"]
    if args.verb in WRITES:
        flush()
        try:
            print(write(argv))
        except StoreError as problem:
            enqueue(argv, str(problem))
            print(f"queued: {args.repo} {args.key}; superlm-loops doctor shows the outbox")
        return 0
    if args.verb == "list":
        flush()
        try:
            host = store_host()
            if host:
                sys.stdout.write(remote(host, argv).stdout)
                return 0
            items = items_here(args.repo, args.all)
        except StoreError as problem:
            print(f"error: {problem}. Run: superlm-loops doctor", file=sys.stderr)
            return 1
        print(json.dumps(items) if args.json else "\n".join(lines(items)))
        return 0
    flush()
    report = doctor_report()
    print(json.dumps(report) if args.json else "\n".join(doctor_lines(report)))
    return 0 if report["reachable"] and not report["queued"] else 1


if __name__ == "__main__":
    sys.exit(main())
