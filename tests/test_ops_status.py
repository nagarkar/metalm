"""Status levels and checks, with fake commands and fetches.

Source: the owner's health thresholds in metalm_ops (26 h / 50 h, /health 200
in 3 s, agent loaded with exit 0, git and docs amber at worst).
"""

from __future__ import annotations

import json
from pathlib import Path
from datetime import UTC, datetime, timedelta

import pytest

from metalm_ops import backup, status
from ops_fixtures import make_cfg

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "hours, level",
    [(None, "red"), (0, "green"), (25.99, "green"), (26, "amber"), (50, "amber"), (50.01, "red")],
)
def test_age_level_boundaries(hours, level):
    assert status.age_level(None if hours is None else timedelta(hours=hours)) == level


AGENT_OK = '{\n\t"LastExitStatus" = 0;\n\t"PID" = 123;\n\t"Label" = "x";\n};'
AGENT_BAD = '{\n\t"LastExitStatus" = -15;\n\t"Label" = "x";\n};'


@pytest.mark.parametrize(
    "reply, level, detail",
    [
        ((0, AGENT_OK), "green", "loaded, running (pid 123)"),
        ((0, AGENT_BAD), "amber", "loaded, not running; last run ended killed by SIGTERM (green needs exit 0)"),
        ((113, "Could not find"), "red", "not loaded"),
    ],
)
def test_agent_levels(monkeypatch, reply, level, detail):
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: reply)
    assert status.agent("com.example.a.serve") == status.Check("agent com.example.a.serve", level, detail)


@pytest.mark.parametrize(
    "code, level, detail", [(200, "green", "port 8700: 200"), (500, "red", "port 8700: HTTP 500"), (0, "red", "port 8700: no answer in 3 s")]
)
def test_health_levels(monkeypatch, code, level, detail):
    monkeypatch.setattr(status, "FETCH", lambda url: code)
    assert status.health(8700) == status.Check("app :8700 /health", level, detail)


def test_malformed_health_response_is_red():
    """Source: metalm_ops health policy: /health must answer 200, otherwise red."""
    import threading
    from socketserver import StreamRequestHandler, TCPServer

    class MalformedHealth(StreamRequestHandler):
        def handle(self):
            while self.rfile.readline().strip():
                pass
            self.wfile.write(b"not an HTTP response\r\n\r\n")

    with TCPServer(("127.0.0.1", 0), MalformedHealth) as httpd:
        httpd.timeout = 2
        thread = threading.Thread(target=httpd.handle_request, daemon=True)
        thread.start()
        try:
            port = httpd.server_address[1]
            row = status.health(port)
            assert row.check == f"app :{port} /health"
            assert row.level == "red"
        finally:
            thread.join(timeout=5)


def test_health_against_real_socket_times_out_fast(monkeypatch):
    import socket
    import time

    assert status.HEALTH_TIMEOUT == 3
    monkeypatch.setattr(status, "HEALTH_TIMEOUT", 0.05)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)  # accepts, never answers
        start = time.monotonic()
        row = status.health(sock.getsockname()[1])
        assert row.level == "red" and time.monotonic() - start < 1


def test_conformance_parses_repos_md():
    md = "| repo | GitHub | status |\n|---|---|---|\n| alm | o/alm | compliant |\n| blm | o/blm | attempted |\n"
    assert status.conformance(md) == {"alm": "compliant", "blm": "attempted"}


def fake_world(prs_created: str = "2026-10-25T00:00:00Z", branches: str = "", gendocs: tuple = (0, ""), checkout: str = "main"):
    def run(argv, cwd):
        if argv[0] == "/bin/launchctl":
            return 0, AGENT_OK
        if argv[:3] == ["git", "branch", "--show-current"]:
            return 0, checkout + "\n"
        if argv[0] == "git":
            return 0, branches
        if argv[0].endswith("gh") and argv[1] == "pr":
            return 0, json.dumps([{"number": 1, "createdAt": prs_created}])
        if argv[0].endswith("gh") and argv[1] == "issue":
            return 0, json.dumps([{"number": 1}, {"number": 2}])
        if argv[0].endswith("metalm-gendocs"):
            return gendocs
        raise AssertionError(argv)

    return run


def test_collect_all_green(tmp_path, monkeypatch):
    repo_dir = tmp_path / "alm"
    (repo_dir / "docs" / "generated").mkdir(parents=True)
    cfg = make_cfg(tmp_path, repos=[{"name": "alm", "path": str(repo_dir), "github": "o/alm", "ports": [8700], "agents": ["com.example.alm.serve"]}])
    monkeypatch.setattr(status, "RUNNER", fake_world())
    monkeypatch.setattr(status, "FETCH", lambda url: 200)
    monkeypatch.setattr(status, "REPOS_MD", tmp_path / "repos.md")
    (tmp_path / "repos.md").write_text("| alm | o/alm | compliant |\n")
    backup.run(cfg, now=NOW - timedelta(hours=2))
    backup.record(cfg, {"kind": "offsite", "ts": (NOW - timedelta(hours=2)).isoformat(), "ok": True})
    got = status.collect(cfg, now=NOW)
    checks = {c["check"]: (c["level"], c["detail"]) for c in got["repos"][0]["checks"]}
    assert checks == {
        "backup store": ("green", "last copy 2 h ago (green under 26 h)"),
        "app :8700 /health": ("green", "port 8700: 200"),
        "agent com.example.alm.serve": ("green", "loaded, running (pid 123)"),
        "main checkout on main": ("green", "main"),
        "unmerged branches": ("green", "none"),
        "open PRs": ("green", "1 open; 0 open more than 7 days"),
        "open issues": ("green", "2"),
        "generated docs": ("green", "current"),
        "metalm row": ("green", "compliant"),
    }
    assert got["level"] == "green" and status.reds(got) == []


def test_collect_amber_and_red(tmp_path, monkeypatch):
    repo_dir = tmp_path / "alm"
    (repo_dir / "docs" / "generated").mkdir(parents=True)
    cfg = make_cfg(tmp_path, repos=[{"name": "alm", "path": str(repo_dir), "github": "o/alm", "ports": [8700]}])
    monkeypatch.setattr(
        status, "RUNNER", fake_world(prs_created="2026-10-01T00:00:00Z", branches="old-work\n", gendocs=(1, "stale: docs/generated/index.md\n"))
    )
    monkeypatch.setattr(status, "FETCH", lambda url: 0)
    monkeypatch.setattr(status, "REPOS_MD", tmp_path / "missing.md")
    got = status.collect(cfg, now=NOW)  # never backed up, never sent off-site
    checks = {c["check"]: c["level"] for c in got["repos"][0]["checks"]}
    assert checks == {
        "main checkout on main": "green",
        "backup store": "red",
        "app :8700 /health": "red",
        "unmerged branches": "amber",
        "open PRs": "amber",
        "open issues": "green",
        "generated docs": "amber",
        "metalm row": "amber",
    }
    jobs = {c["check"]: c["level"] for c in got["jobs"]}
    assert jobs["B2 snapshot"] == "red"
    assert got["level"] == "red"
    assert "alm: app :8700 /health: port 8700: no answer in 3 s" in status.reds(got)


def test_failed_local_run_is_red_with_reason(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path, databases=[{"repo": "alm", "name": "x", "path": str(tmp_path / "gone.sqlite")}])
    monkeypatch.setattr(status, "RUNNER", fake_world())
    backup.run(cfg, now=NOW)
    got = status.collect(cfg, now=NOW)
    row = next(c for c in got["jobs"] if c["check"] == "last local run")
    assert row["level"] == "red" and "alm/x: no database at" in row["detail"]


def test_database_only_repo_gets_a_card(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(status, "RUNNER", fake_world())
    got = status.collect(cfg, now=NOW)
    assert [r["name"] for r in got["repos"]] == ["alm"]


@pytest.mark.parametrize(
    "branch, level, detail",
    [
        ("main", "green", "main"),
        ("ai-writing-patterns", "red", "on ai-writing-patterns: commit or push it, then git switch main"),
        ("", "red", "on a detached HEAD: commit or push it, then git switch main"),
    ],
)
def test_main_checkout_must_be_on_main(tmp_path, monkeypatch, branch, level, detail):
    """Source: coding.md owner rule of 2026-10-25 (a session left metalm's main checkout on its branch)."""
    monkeypatch.setattr(status, "RUNNER", fake_world(checkout=branch))
    from metalm_ops.config import Repo

    assert status.checkout_row(Repo("alm", tmp_path)) == status.Check("main checkout on main", level, detail)


def test_gh_found_without_homebrew_on_path(monkeypatch):
    """Incident 2026-10-25: under launchd every PR and issue row read "gh failed" because PATH lacked Homebrew."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    found = status.gh()
    assert found in status.GH_PLACES or found.endswith("/gh")
    assert found != "gh" or not any(Path(p).is_file() for p in status.GH_PLACES)


def test_every_non_green_row_says_why(tmp_path, monkeypatch):
    """Source: the owner on 2026-10-25: "The amber findings don't explain why it's amber."."""
    repo_dir = tmp_path / "alm"
    (repo_dir / "docs" / "generated").mkdir(parents=True)
    cfg = make_cfg(tmp_path, repos=[{"name": "alm", "path": str(repo_dir), "github": "o/alm", "agents": ["com.example.alm.serve"]}])

    def world(argv, cwd):
        if argv[0] == "/bin/launchctl":
            return 0, AGENT_BAD
        return fake_world(prs_created="2026-10-01T00:00:00Z", branches="a\nb\n", gendocs=(1, "stale: docs/generated/index.md\n"))(argv, cwd)

    monkeypatch.setattr(status, "RUNNER", world)
    monkeypatch.setattr(status, "REPOS_MD", tmp_path / "repos.md")
    (tmp_path / "repos.md").write_text("| alm | o/alm | unchecked |\n")
    backup.run(cfg, now=NOW - timedelta(hours=30))
    got = {c["check"]: c["detail"] for c in status.collect(cfg, now=NOW)["repos"][0]["checks"] if c["level"] != "green"}
    assert got == {
        "backup store": "last copy 30 h ago (amber 26-50 h, red over 50 h)",
        "agent com.example.alm.serve": "loaded, not running; last run ended killed by SIGTERM (green needs exit 0)",
        "unmerged branches": "2 local branches not merged into main",
        "open PRs": "1 open; 1 open more than 7 days (amber while any PR is older than 7 days)",
        "generated docs": "stale, regenerate with metalm-gendocs: docs/generated/index.md",
        "metalm row": "docs/repos.md says unchecked; green needs compliant or adopted",
    }


def test_overlapping_saves_publish_complete_statuses(monkeypatch):
    """The CLI and dashboard may save concurrently without sharing a temporary file."""
    cfg = make_cfg(Path("audit"), databases=[])
    first = {"level": "red", "repos": [{"name": "alm"}]}
    second = {"level": "green", "repos": []}
    files, published = {}, []
    overlap = True

    def write_text(path, text):
        files[path] = text
        return len(text)

    def replace(path, target):
        nonlocal overlap
        if overlap:
            overlap = False
            status.save(cfg, second)  # Another process finishes before this rename.
        if path not in files:
            raise FileNotFoundError(path)
        files[target] = files.pop(path)
        published.append(json.loads(files[target]))
        return target

    monkeypatch.setattr(Path, "mkdir", lambda *args, **kwargs: None)
    monkeypatch.setattr(Path, "write_text", write_text)
    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(Path, "unlink", lambda path, missing_ok=False: files.pop(path, None))
    path = status.save(cfg, first)
    assert published == [second, first]
    assert set(files) == {path}
    assert json.loads(files[path]) == first


def test_failed_command_says_what_it_said(tmp_path, monkeypatch):
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: (1, "\nfatal: not a git repository\n"))
    from metalm_ops.config import Repo

    assert status.checkout_row(Repo("alm", tmp_path)).detail == "git failed: fatal: not a git repository"


@pytest.mark.parametrize(
    "outcome, hours, loaded, level, detail",
    [
        (None, 0, True, "amber", "no run yet"),
        ("failed", 37, False, "red", "last run failed: suite failed"),
        ("merged", 36, True, "green", "merged: 36 h ago"),
        ("merged", 37, True, "red", "last run 37 h ago; expected within 36 h"),
        ("merged", 37, False, "amber", "last run 37 h ago; expected within 36 h"),
        ("skipped", 1, False, "green", "skipped: 1 h ago"),
    ],
)
def test_improve_latest_run_status(tmp_path, monkeypatch, outcome, hours, loaded, level, detail):
    """Preserve failure priority, the age boundary and the missing-agent distinction."""
    from types import SimpleNamespace

    from metalm_ops.improve import brake, store

    cfg = SimpleNamespace(state_dir=tmp_path, improve=SimpleNamespace(enabled=True))
    runs = [] if outcome is None else [{"finished": (NOW - timedelta(hours=hours)).isoformat(), "outcome": outcome, "reason": "suite failed"}]

    def read_brake(configuration, *, fetch):
        assert configuration is cfg and fetch is False
        return []

    def read_runs(configuration, *, repo, limit):
        assert configuration is cfg and repo == "alm" and limit == 1
        return runs

    monkeypatch.setattr(brake, "read", read_brake)
    monkeypatch.setattr(store, "read_runs", read_runs)
    assert status.improve_row(cfg, "alm", NOW, loaded=loaded) == status.Check("auto-improve", level, detail)
