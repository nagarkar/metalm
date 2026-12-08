"""lm-serve-check: is this app's page already being served, here or on another of the owner's Macs?

An app is served from one Mac at a time (guidelines/operations.md, "Two Macs"). The app's tailnet HTTPS
port is the same number on every Mac, so a `/health` answer on that port is the flag: no separate
record says who serves what. Run this before `tailscale serve` for an app.

    lm-serve-check PORT [--json] [--timeout SECONDS]

Exit 0: no other Mac answers, so serving here is fine. Exit 3: another Mac answers; ask the owner
whether to open the page there or serve it here, and do what they say. Exit 2: Tailscale is not
running on this Mac. It reads only: it never starts, stops or changes a server or a serve mapping.
"""

from __future__ import annotations

import argparse
import json
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TAILSCALE_PATHS = ("/usr/local/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
FREE, ELSEWHERE, NO_TAILSCALE = 0, 3, 2


def tailscale_bin() -> str | None:
    found = shutil.which("tailscale")
    return found or next((p for p in TAILSCALE_PATHS if Path(p).exists()), None)


def tailnet_status() -> dict | None:
    """`tailscale status --json`, or None when Tailscale is missing or stopped."""
    binary = tailscale_bin()
    if not binary:
        return None
    try:
        done = subprocess.run([binary, "status", "--json"], capture_output=True, text=True, timeout=20)
        return json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None


def macs(status: dict) -> tuple[str, list[str]]:
    """This Mac's tailnet name, and the names of the other Macs that are online (phones cannot serve)."""
    name = lambda node: (node.get("DNSName") or "").rstrip(".")  # noqa: E731
    others = [name(peer) for peer in (status.get("Peer") or {}).values() if peer.get("OS") == "macOS" and peer.get("Online") and name(peer)]
    return name(status.get("Self") or {}), sorted(others)


def answers(host: str, port: int, timeout: float) -> bool:
    """True when the app's /health answers 200 at this tailnet name and port."""
    try:
        with urllib.request.urlopen(f"https://{host}:{port}/health", timeout=timeout, context=ssl.create_default_context()) as reply:
            return reply.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def check(port: int, timeout: float = 20.0, status: dict | None = None, probe=answers) -> dict:
    """Where the port answers: {"here": name, "served_here": bool, "served_elsewhere": [names]}."""
    status = tailnet_status() if status is None else status
    if not status:
        return {"error": "Tailscale is not running on this Mac. Open the Tailscale app, then run this again"}
    here, others = macs(status)
    with ThreadPoolExecutor(max_workers=8) as pool:  # the first HTTPS hit on a name can take ~12 s
        hits = list(pool.map(lambda host: probe(host, port, timeout), [here, *others]))
    return {"port": port, "here": here, "served_here": hits[0], "served_elsewhere": [h for h, up in zip(others, hits[1:]) if up]}


def report(found: dict) -> tuple[str, int]:
    if "error" in found:
        return "error: " + found["error"], NO_TAILSCALE
    port, here = found["port"], found["here"]
    if found["served_elsewhere"]:
        where = ", ".join(f"https://{host}:{port}" for host in found["served_elsewhere"])
        also = f" It also answers here (https://{here}:{port}): two Macs are serving it." if found["served_here"] else ""
        return f"port {port} is served on another Mac: {where}.{also} Ask the owner: open it there, or serve it here?", ELSEWHERE
    if found["served_here"]:
        return f"port {port} is served here only: https://{here}:{port}", FREE
    return f"port {port} answers on no Mac. Serving it here is fine: https://{here}:{port}", FREE


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lm-serve-check", description=__doc__.split("\n\n")[0])
    parser.add_argument("port", type=int, help="the app's tailnet HTTPS port (the served-apps table in ~/.claude/CLAUDE.md)")
    parser.add_argument("--json", action="store_true", help="print the finding as JSON")
    parser.add_argument("--timeout", type=float, default=20.0, help="seconds to wait for each Mac (default 20)")
    args = parser.parse_args(argv)
    found = check(args.port, args.timeout)
    line, code = report(found)
    print(json.dumps(found) if args.json else line, file=sys.stderr if code == NO_TAILSCALE and not args.json else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
