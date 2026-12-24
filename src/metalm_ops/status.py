"""Status collector: one green/amber/red row per check, per repo, for the dashboard and `status`.

Reads only local facts plus `gh`: run rows and backup folders on disk, each
app's `/health` on loopback, `launchctl list`, `git`, `gh`, and
`metalm-gendocs --dry-run`. It never opens a repo's database.
"""

from __future__ import annotations

import http.client
import json
import re
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from metalm_ops import backup, hosts
from metalm_ops.config import Config, Repo

GREEN, AMBER, RED = "green", "amber", "red"
ORDER = {GREEN: 0, AMBER: 1, RED: 2}
FRESH = timedelta(hours=26)
STALE = timedelta(hours=50)
HEALTH_TIMEOUT = 3.0
OLD_PR = timedelta(days=7)
REPOS_MD = Path(__file__).resolve().parents[2] / "docs" / "repos.md"

GH_PLACES = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh")  # launchd's PATH has neither

RUNNER = None  # tests set a fake: (argv, cwd) -> (returncode, output)
FETCH = None  # tests set a fake: url -> status code (0 when unreachable)


@dataclass(frozen=True, slots=True)
class Check:
    check: str
    level: str
    detail: str


def _run(argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
    if RUNNER is not None:
        return RUNNER(argv, cwd)
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return proc.returncode, proc.stdout + proc.stderr


def gh() -> str:
    """Full path to gh: launch agents run with a PATH that lacks Homebrew."""
    return shutil.which("gh") or next((p for p in GH_PLACES if Path(p).is_file()), "gh")


def _fetch(url: str) -> int:
    if FETCH is not None:
        return FETCH(url)
    try:
        with urllib.request.urlopen(url, timeout=HEALTH_TIMEOUT) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException):
        return 0


def age_level(age: timedelta | None) -> str:
    """Green under 26 h, amber from 26 h to 50 h, red over 50 h or never. (owner)"""
    if age is None or age > STALE:
        return RED
    return GREEN if age < FRESH else AMBER


def _first_line(out: str) -> str:
    return next((line.strip() for line in out.splitlines() if line.strip()), "no output")[:160]


def _signal(code: int) -> str:
    """'-15' -> 'killed by SIGTERM'; launchd reports a signal death as a negative exit."""
    import signal

    try:
        return f"killed by {signal.Signals(-code).name}" if code < 0 else f"exit {code}"
    except ValueError:
        return f"exit {code}"


def _age_line(what: str, age: timedelta | None) -> str:
    """'last copy 30 h ago (green under 26 h, red over 50 h)'."""
    if age is None:
        return f"no {what} yet (red until the first one)"
    level = age_level(age)
    rule = "green under 26 h" if level == GREEN else ("amber 26-50 h, red over 50 h" if level == AMBER else "red over 50 h")
    return f"last {what} {_age_text(age)} ({rule})"


def _age_text(age: timedelta | None) -> str:
    if age is None:
        return "never"
    hours = age.total_seconds() / 3600
    return f"{hours:.0f} h ago" if hours >= 1 else f"{age.total_seconds() / 60:.0f} min ago"


def health(port: int) -> Check:
    code = _fetch(f"http://127.0.0.1:{port}/health")
    if code == 200:
        return Check(f"app :{port} /health", GREEN, f"port {port}: 200")
    return Check(f"app :{port} /health", RED, f"port {port}: " + (f"HTTP {code}" if code else "no answer in 3 s"))


def agent(label: str, *, host: str = "", where: str = "") -> Check:
    """A launch agent on this Mac, or with `host` on the other Mac over a key login (`where` names that Mac)."""
    name = f"agent {label}" + (f" on {where}" if where else "")
    if host:
        code, out = _run(backup.ssh_command(host, f"/bin/launchctl list {shlex.quote(label)}"))
        if code == 255:
            return Check(name, AMBER, f"{where or host} does not answer over ssh {host}: {_first_line(out)}")
    else:
        code, out = _run(["/bin/launchctl", "list", label])
    if code != 0:
        return Check(name, RED, "not loaded")
    pid = re.search(r'"PID"\s*=\s*(\d+)', out)
    status = re.search(r'"LastExitStatus"\s*=\s*(-?\d+)', out)
    last = int(status.group(1)) if status else 0
    running = f"running (pid {pid.group(1)})" if pid else "not running"
    if last != 0:
        return Check(name, AMBER, f"loaded, {running}; last run ended {_signal(last)} (green needs exit 0)")
    return Check(name, GREEN, f"loaded, {running}")


def placed_agents(repo: str, labels: tuple[str, ...], placed: hosts.Hosts | None) -> list[Check]:
    """A repo's agents, checked on the Mac hosts.toml makes its primary; an agent also loaded here is amber (one Mac per job)."""
    if placed is None or placed.runs_here(repo) is not False:
        return [agent(label) for label in labels]
    primary = placed.primary(repo)
    rows = []
    for label in labels:
        rows.append(agent(label, host=hosts.OTHER_MAC, where=primary))
        if agent(label).level != RED:
            rows.append(
                Check(f"agent {label} on {placed.this_mac}", AMBER, f"loaded here, but hosts.toml runs {repo} on {primary}: unload it here once it runs there")
            )
    return rows


def hosts_row() -> tuple[Check, hosts.Hosts | None]:
    """hosts.toml and mac.toml read cleanly, and this Mac knows its name."""
    try:
        placed = hosts.load()
    except hosts.HostsError as exc:
        return Check("hosts.toml", RED, str(exc)), None
    if placed is None:
        return Check("hosts.toml", GREEN, "none: every repo runs on this Mac (hosts.example.toml shows the shape)"), None
    if not placed.this_mac:
        return Check("hosts.toml", AMBER, f"no {hosts.MAC_FILE}: this Mac does not know its name, so every repo runs here"), placed
    moved = sorted(name for name, p in placed.repos.items() if p.primary != placed.this_mac)
    return Check("hosts.toml", GREEN, f"this Mac is {placed.this_mac}" + (f"; on another Mac: {', '.join(moved)}" if moved else "")), placed


def checkout_row(repo: Repo) -> Check:
    """Red when the repo's main checkout is not on `main` (coding.md, owner rule of 2026-10-25)."""
    code, out = _run(["git", "branch", "--show-current"], repo.path)
    branch = out.strip()
    if code != 0:
        return Check("main checkout on main", RED, f"git failed: {_first_line(out)}")
    if branch == "main":
        return Check("main checkout on main", GREEN, "main")
    return Check("main checkout on main", RED, f"on {branch or 'a detached HEAD'}: commit or push it, then git switch main")


def git_rows(repo: Repo, now: datetime) -> list[Check]:
    rows = [checkout_row(repo)]
    code, out = _run(["git", "branch", "--format=%(refname:short)", "--no-merged", "main"], repo.path)
    if code == 0:
        branches = [b for b in out.split() if b]
        rows.append(Check("unmerged branches", AMBER if branches else GREEN, f"{len(branches)} local branches not merged into main" if branches else "none"))
    else:
        rows.append(Check("unmerged branches", AMBER, f"git failed: {_first_line(out)}"))
    if not repo.github:
        return rows
    code, out = _run([gh(), "pr", "list", "--repo", repo.github, "--state", "open", "--json", "number,createdAt", "--limit", "200"])
    if code == 0:
        prs = json.loads(out or "[]")
        old = [p for p in prs if now - datetime.fromisoformat(p["createdAt"].replace("Z", "+00:00")) > OLD_PR]
        rows.append(
            Check(
                "open PRs",
                AMBER if old else GREEN,
                f"{len(prs)} open; {len(old)} open more than 7 days" + (" (amber while any PR is older than 7 days)" if old else ""),
            )
        )
    else:
        rows.append(Check("open PRs", AMBER, f"gh failed: {_first_line(out)}"))
    code, out = _run([gh(), "issue", "list", "--repo", repo.github, "--state", "open", "--json", "number", "--limit", "1000"])
    rows.append(Check("open issues", GREEN, f"{len(json.loads(out or '[]'))}") if code == 0 else Check("open issues", AMBER, f"gh failed: {_first_line(out)}"))
    return rows


def docs_row(repo: Repo) -> Check | None:
    if not (repo.path / "docs" / "generated").is_dir():
        return None
    gendocs = Path(sys.executable).with_name("metalm-gendocs")
    code, out = _run([str(gendocs), "--dry-run", "--root", str(repo.path)])
    if code == 0:
        return Check("generated docs", GREEN, "current")
    stale = [line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("stale: ")]
    return Check("generated docs", AMBER, f"stale, regenerate with metalm-gendocs: {', '.join(stale)}" if stale else f"could not check: {_first_line(out)}")


def conformance(repos_md: str) -> dict[str, str]:
    """repo -> status column of docs/repos.md."""
    found = {}
    for line in repos_md.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and cells[2] in {"compliant", "adopted", "attempted", "unchecked"}:
            found[cells[0]] = cells[2]
    return found


def collect(cfg: Config, *, now: datetime | None = None) -> dict:
    """Every check for every repo, plus the backup jobs themselves."""
    now = now or datetime.now(UTC)
    copies = backup.latest_copies(cfg)
    runs = backup.read_runs(cfg)
    offsite_ok = [r for r in runs if r.get("kind") == "offsite" and r.get("ok")]
    offsite_age = now - datetime.fromisoformat(offsite_ok[-1]["ts"]) if offsite_ok else None
    checks_run = [r for r in runs if r.get("kind") == "check"]
    rows_md = conformance(REPOS_MD.read_text()) if REPOS_MD.exists() else {}

    host_check, placed = hosts_row()
    jobs = [agent(cfg.backup_label), agent(cfg.serve_label), host_check]
    improve_agent = agent(cfg.improve_label) if cfg.improve is not None else None
    if improve_agent:
        jobs.append(improve_agent)
    local_runs = [r for r in runs if r.get("kind") == "local"]
    if local_runs and not local_runs[-1]["ok"]:
        failed = [f"{i['repo']}/{i['name']}: {i['detail']}" for i in local_runs[-1]["items"] if not i["ok"]]
        jobs.append(Check("last local run", RED, "; ".join(failed)))
    jobs.append(Check("B2 snapshot", age_level(offsite_age), _age_line("snapshot", offsite_age)))
    if checks_run and not checks_run[-1]["ok"]:
        jobs.append(Check("restic check", RED, checks_run[-1].get("detail", "failed")))

    names = [r.name for r in cfg.repos] + sorted({d.repo for d in cfg.databases} - {r.name for r in cfg.repos})
    by_name = {r.name: r for r in cfg.repos}
    repos = []
    for name in names:
        rows: list[Check] = []
        for db in (d for d in cfg.databases if d.repo == name):
            when = copies.get((db.repo, db.name))
            age = now - when if when else None
            rows.append(Check(f"backup {db.name}", age_level(age), _age_line("copy", age)))
        repo = by_name.get(name)
        if repo:
            rows.extend(health(port) for port in repo.ports)
            rows.extend(placed_agents(name, repo.agents, placed))
            if repo.path.is_dir():
                rows.extend(git_rows(repo, now))
                doc = docs_row(repo)
                if doc:
                    rows.append(doc)
            else:
                rows.append(Check("checkout", AMBER, f"no folder at {repo.path}"))
            status = rows_md.get(name, "not listed")
            ok = status in {"compliant", "adopted"}
            rows.append(Check("metalm row", GREEN if ok else AMBER, status if ok else f"docs/repos.md says {status}; green needs compliant or adopted"))
        if cfg.improve is not None and any(selected.name == name for selected in cfg.improve.repos):
            rows.append(improve_row(cfg, name, now, loaded=improve_agent.level != RED))
        repos.append({"name": name, "level": worst(rows), "checks": [asdict(c) for c in rows]})
    every = jobs + [Check(c["check"], c["level"], c["detail"]) for r in repos for c in r["checks"]]
    return {"generated": now.isoformat(), "level": worst(every), "jobs": [asdict(c) for c in jobs], "repos": repos}


def worst(checks: list[Check]) -> str:
    """Return the most severe level among checks (red, then amber, then green), or green for an empty list."""
    return max((c.level for c in checks), key=ORDER.__getitem__, default=GREEN)


def reds(status: dict) -> list[str]:
    """'<repo>: <check>: <detail>' for every red check."""
    out = [f"backups: {c['check']}: {c['detail']}" for c in status["jobs"] if c["level"] == RED]
    for r in status["repos"]:
        out += [f"{r['name']}: {c['check']}: {c['detail']}" for c in r["checks"] if c["level"] == RED]
    return out


def save(cfg: Config, status: dict) -> Path:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.state_dir / "status.json"
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(status, indent=1, sort_keys=True))
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def improve_row(configuration: Config, repository: str, now: datetime, *, loaded: bool) -> Check:
    """Report missed or failed improvement runs without creating the ledger."""
    from metalm_ops.improve import brake, store

    directory = configuration.state_dir / "improve"
    if (directory / "PAUSE").exists() or not configuration.improve.enabled:
        return Check("auto-improve", AMBER, "paused")
    try:
        entry = next((item for item in brake.read(configuration, fetch=False) if item["repo"] == repository), None)
    except Exception as error:
        return Check("auto-improve", RED, f"cannot read brake: {error}")
    if entry:
        return Check("auto-improve", AMBER, brake.reason(entry))
    runs = store.read_runs(configuration, repo=repository, limit=1)
    if not runs:
        return Check("auto-improve", AMBER, "no run yet")
    return _latest_improve_check(runs[0], now, loaded=loaded)


def _latest_improve_check(latest: dict, now: datetime, *, loaded: bool) -> Check:
    """Assess the latest run's outcome and age, with failures taking priority."""
    age = now - datetime.fromisoformat(latest["finished"])
    if latest["outcome"] == "failed":
        return Check("auto-improve", RED, f"last run failed: {latest['reason']}")
    if age > timedelta(hours=36):
        return Check("auto-improve", RED if loaded else AMBER, f"last run {_age_text(age)}; expected within 36 h")
    return Check("auto-improve", GREEN, f"{latest['outcome']}: {_age_text(age)}")
