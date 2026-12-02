"""Bug hunts (#114): the quota pace, the failing-test proof, and which repositories are hunted."""

import os
import stat
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from improve_fixtures import PROPOSAL, World, git
from metalm_ops.config import ConfigError, Improve, Repo, parse
from metalm_ops.improve import brake, cadence, gates, lenses, process, quota, run, signals, store

NOW = datetime(2026, 12, 2, 13, 10).astimezone()
BUGGY = "def last(items):\n    return items[0]\n"
FIXED = "def last(items):\n    return items[-1]\n"
TEST = "from sample import last\n\n\ndef test_last():\n    assert last([1, 2]) == 2\n"


def answer(used=1, resets=None, window=quota.WEEK_MIN):
    resets = resets or NOW + timedelta(days=6)
    return {"rateLimits": {"primary": {"usedPercent": used, "windowDurationMins": window, "resetsAt": int(resets.timestamp())}, "secondary": None}}


# --- the pace ---


@pytest.mark.parametrize("elapsed_days,allowed", [(0, 10), (1, 20), (3.5, 45), (6, 70), (7, 70)])
def test_the_target_is_spread_over_the_week_one_day_ahead(elapsed_days, allowed):
    reading = quota.Reading(0, NOW + timedelta(days=7 - elapsed_days), timedelta(days=7))
    assert quota.allowance(70, reading, NOW) == pytest.approx(allowed)


def test_the_weekly_window_is_found_in_either_slot(monkeypatch):
    weekly = answer(used=12)["rateLimits"]["primary"]
    monkeypatch.setattr(quota, "_ask", lambda binary: {"rateLimits": {"primary": {"usedPercent": 90, "windowDurationMins": 300}, "secondary": weekly}})
    assert quota.read(Improve()).used == 12


@pytest.mark.parametrize("reply", [{}, {"rateLimits": None}, answer(window=300)])
def test_an_unusable_quota_answer_is_an_error_never_a_guess(monkeypatch, reply):
    monkeypatch.setattr(quota, "_ask", lambda binary: reply)
    with pytest.raises(quota.QuotaError):
        quota.read(Improve())


def server(tmp_path: Path, body: str) -> str:
    binary = tmp_path / "codex"
    binary.write_text(f"#!{sys.executable}\nimport json, sys, time\n{body}")
    binary.chmod(0o755)
    return str(binary)


def test_the_app_server_is_asked_with_stdin_held_open(tmp_path):
    binary = server(
        tmp_path,
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        "    if message.get('id') == 2:\n"
        "        assert message['method'] == 'account/rateLimits/read'\n"
        "        print(json.dumps({'method': 'notice'})); print(json.dumps({'id': 2, 'result': {'ok': 1}}), flush=True)\n"
        "time.sleep(60)\n",
    )
    assert quota._ask(binary, timeout=20) == {"ok": 1}


def test_a_silent_app_server_is_stopped(tmp_path):
    with pytest.raises(quota.QuotaError, match="no quota answer"):
        quota._ask(server(tmp_path, "time.sleep(60)\n"), timeout=1)


def test_the_target_must_be_a_percentage(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    assert world.config.improve.quota_target_percent == 0
    world.data["improve"]["quota_target_percent"] = 101
    with pytest.raises(ConfigError, match="quota_target_percent"):
        parse(world.data)


# --- the proof, with real git and real pytest ---


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    (root / "src/sample").mkdir(parents=True)
    (root / "src/sample/__init__.py").write_text(BUGGY)
    (root / "src/sample/__init__.py").chmod(0o755)
    git(tmp_path, "init", "-q", "-b", "main", str(root))
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    (root / ".venv/bin").mkdir(parents=True)
    # Not a symlink: a linked python finds no site-packages outside its own venv.
    (root / ".venv/bin/python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (root / ".venv/bin/python").chmod(0o755)
    (tmp_path / "run").mkdir()
    return root


def prove(root, fix=FIXED, test=TEST, extra=()):
    """Apply a fix and a test, run the suite as the gate does, then check the proof."""
    directory = root.parent / "run"
    (root / "src/sample/__init__.py").write_text(fix)
    (root / "tests").mkdir()
    (root / "tests/test_last.py").write_text(test)
    environment = {**os.environ, "PYTHONPATH": str(root / "src")}
    subprocess.run([sys.executable, "-m", "pytest", "-q", f"--junitxml={directory / 'junit.xml'}"], cwd=root, env=environment, capture_output=True)
    paths = ["src/sample/__init__.py", "tests/test_last.py", *extra]
    return gates.prove(Repo("sample", root), root, directory, "HEAD", paths, signals.is_test)


def test_a_test_that_fails_before_and_passes_after_proves_the_bug(project):
    assert prove(project) == ["tests.test_last::test_last"]
    module = project / "src/sample/__init__.py"
    assert module.read_text() == FIXED and stat.S_IMODE(module.stat().st_mode) == 0o755  # the fix is back, byte for byte


def test_a_test_that_passes_on_the_original_code_proves_nothing(project):
    with pytest.raises(gates.NotProven, match="passes on the original code"):
        prove(project, test="from sample import last\n\n\ndef test_last():\n    assert last([1]) == 1\n")
    assert (project / "src/sample/__init__.py").read_text() == FIXED


@pytest.mark.parametrize(
    "test",
    [
        "import sample\n\n\ndef test_new():\n    assert sample.final([1, 2]) == 2\n",  # only the fix has this name
        "def test_new():\n    from sample import final\n\n    assert final([1, 2]) == 2\n",
    ],
)
def test_calling_a_name_only_the_fix_adds_is_no_proof(project, test):
    with pytest.raises(gates.NotProven, match="wrong behaviour"):
        prove(project, fix=BUGGY + "\n\ndef final(items):\n    return items[-1]\n", test=test)


def test_a_test_file_that_cannot_be_imported_on_the_original_code_is_no_proof(project):
    with pytest.raises(gates.NotProven, match="could not be collected"):
        prove(project, fix=FIXED + "\n\nNEW = 1\n", test="from sample import NEW, last\n\n\ndef test_last():\n    assert last([1, 2]) == 2\n")


def test_a_test_that_also_fails_with_the_fix_is_no_proof(project):
    with pytest.raises(gates.NotProven, match="wrong behaviour"):
        prove(project, test="from sample import last\n\n\ndef test_last():\n    assert last([1, 2]) == 3\n")


def test_a_file_the_fix_adds_is_taken_away_for_the_proof_and_put_back(project):
    (project / "src/sample/helper.py").write_text("OFFSET = -1\n")
    fix = "def last(items):\n    from sample.helper import OFFSET\n\n    return items[OFFSET]\n"
    assert prove(project, fix=fix, extra=["src/sample/helper.py"])
    assert (project / "src/sample/helper.py").read_text() == "OFFSET = -1\n"


def test_a_change_without_a_test_or_without_a_fix_is_no_proof(project):
    for paths in (["src/sample/__init__.py"], ["tests/test_last.py"]):
        with pytest.raises(gates.NotProven, match="both a fix and a Python test"):
            gates.prove(Repo("sample", project), project, project.parent / "run", "HEAD", paths, signals.is_test)


# --- where a hunt starts ---


def test_recently_changed_files_come_first_then_long_ones(tmp_path):
    for name, lines in (("long", 300), ("busy", 60), ("short", 10), ("done", 400)):
        (tmp_path / f"{name}.py").write_text("x = 1\n" * lines)
    report = {"churned": ["busy.py"], "tested_by": {f"{name}.py": [] for name in ("long", "busy", "short", "done")}}
    found = signals.hunt_targets(tmp_path, report, avoid={"bug-hunt:done.py:module"})
    assert [item["path"] for item in found] == ["busy.py", "long.py"]


# --- hunts in a slot ---


@pytest.fixture
def hunting(tmp_path, monkeypatch):
    """Two repositories whose regular lenses are done, an unused quota, and a proof that holds."""
    world = World(tmp_path, monkeypatch, names=("alm", "blm"), quota_target_percent=70, max_codex_calls_per_day=6)
    world.used = 1
    world.clock = NOW
    world.proposal = {**PROPOSAL, "lens": "bugs", "category": "bugs"}
    monkeypatch.setattr(signals, "HUNT_LINES", 1)
    monkeypatch.setattr(run, "NOW", lambda: world.clock)
    monkeypatch.setattr(quota, "_ask", lambda binary: answer(used=world.used))
    monkeypatch.setattr(gates, "prove", lambda *arguments: ["tests.test_sample::test_add"])
    plan = cadence.plan
    monkeypatch.setattr(cadence, "plan", lambda *args, **kwargs: {**plan(*args, **kwargs), "due": False, "reason": "cadence satisfied"})
    return world


def hunted(board):
    return [row for row in board["rows"] if row.get("lens") == "bugs"]


def test_quiet_repositories_are_hunted_and_a_proven_bug_is_merged(hunting):
    board = run.run(hunting.config)
    rows = hunted(board)
    assert {row["repo"] for row in rows} == {"alm", "blm"}
    assert rows[0]["outcome"] == "merged" and rows[0]["finding"] == "bug-hunt:src/sample/__init__.py:module"
    assert "Proof of the bug: tests.test_sample::test_add fails on the original code and passes with the fix." in hunting.bodies[0]
    verify = next(text for role, text, _ in hunting.prompts if role == "verify")
    assert "Checked by the system" in verify
    proposer = next(arguments for role, _, arguments in hunting.prompts if role == "propose")
    assert proposer[proposer.index("-s") + 1] == "read-only"
    assert board["hunt"]["stopped"] == "no repository has a file due for a hunt"  # one file each, not hunted twice
    hunting.assert_cleaned()


def test_no_hunt_once_the_quota_is_on_pace(hunting):
    hunting.used = 20  # day 1 of the window: 70% * 2/7
    board = run.run(hunting.config)
    assert not hunted(board) and not hunting.prompts
    assert board["hunt"]["stopped"].startswith("on pace: 20% of the weekly Codex quota used, 20.0% planned")
    assert run.status(hunting.config)["hunt"]["used"] == 20


def test_the_quota_is_read_again_before_every_hunt(hunting, monkeypatch):
    original = run._run_repo

    def spend(*arguments, **options):
        hunting.used += 30
        return original(*arguments, **options)

    monkeypatch.setattr(run, "_run_repo", spend)
    assert len(hunted(run.run(hunting.config))) == 1


def test_an_unreadable_quota_stops_hunting(hunting, monkeypatch):
    def broken(binary):
        raise quota.QuotaError("no answer")

    monkeypatch.setattr(quota, "_ask", broken)
    board = run.run(hunting.config)
    assert not hunted(board) and board["hunt"]["stopped"] == "no answer"


def test_hunts_are_off_without_a_target(hunting):
    hunting.configure(quota_target_percent=0)
    board = run.run(hunting.config)
    assert not hunted(board) and board["hunt"] == {}


def test_a_repository_can_leave_hunts_out(hunting):
    hunting.data["improve"]["repo"][0]["lenses"] = ["readability"]
    hunting.data["improve"]["repo"][1]["lenses"] = ["readability", "bugs"]
    hunting.configure()
    assert {row["repo"] for row in hunted(run.run(hunting.config))} == {"blm"}


def test_a_braked_repository_is_not_hunted(hunting, monkeypatch):
    read = brake.read
    entry = {"repo": "alm", "since": NOW.isoformat(), "reason": "rejected", "summary": "fixture", "runs": [], "prs": []}
    monkeypatch.setattr(brake, "read", lambda *args, **kwargs: [*read(*args, **kwargs), entry])
    assert {row["repo"] for row in hunted(run.run(hunting.config))} == {"blm"}


def test_the_daily_codex_cap_still_holds(hunting):
    hunting.configure(max_codex_calls_per_day=1)
    board = run.run(hunting.config)
    assert len(hunted(board)) == 1 and board["hunt"]["stopped"] == "daily cap reached (Codex calls)"


def test_no_hunt_starts_late_in_a_slot(hunting, monkeypatch):
    original = run._run_repo

    def slow(*arguments, **options):
        row = original(*arguments, **options)
        hunting.clock += timedelta(minutes=151)
        return row

    monkeypatch.setattr(run, "_run_repo", slow)
    board = run.run(hunting.config)
    assert len(hunted(board)) == 1 and "after the slot" in board["hunt"]["stopped"]


def test_an_unproven_bug_opens_no_pull_request_and_is_no_failure(hunting, monkeypatch):
    def unproven(*arguments):
        raise gates.NotProven("the new test passes on the original code")

    monkeypatch.setattr(gates, "prove", unproven)
    board = run.run(hunting.config)
    assert {row["outcome"] for row in hunted(board)} == {"skipped"} and not hunting.bodies and board["ok"]
    assert hunted(board)[0]["reason"] == "proposer found nothing: bug not proven: the new test passes on the original code"


def test_hunts_stop_when_codex_cannot_run(hunting):
    hunting.proposal_exit = (1, "broken")
    board = run.run(hunting.config)
    assert len(hunted(board)) == run.HUNT_FAILURES and "could not run" in board["hunt"]["stopped"]


def test_a_dry_run_shows_the_pace_and_writes_nothing(hunting):
    board = run.run(hunting.config, dry_run=True)
    assert board["hunt"]["used"] == 1 and board["hunt"]["reason"] == ""
    assert not hunting.prompts and quota.last(hunting.config) is None


def test_one_hunt_can_be_forced_whatever_the_pace(hunting):
    hunting.used = 99
    board = run.run(hunting.config, repo="alm", lens="bugs")
    assert [row["outcome"] for row in board["rows"]] == ["merged"]


def test_a_hunt_never_uses_up_a_lens_run_or_hides_a_stalled_repository(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    store.initialize(world.config)

    def record(number, lens, outcome, reason):
        when = (NOW + timedelta(minutes=number)).isoformat()
        row = {"run_id": f"r{number}", "repo": "alm", "started": when, "finished": when, "outcome": outcome, "category": lens, "title": None}
        store.record_run(
            world.config, {**row, "reason": reason, "codex_calls": 1, "model": "fixture", "checkout_updated": False, "pr_number": None, "pr_url": None}
        )

    record(0, "bugs", "merged", "merged")
    plan = cadence.plan(world.config, world.config.improve.repos[0], world.config.repos[0], NOW, fetch=False)
    assert plan["today"] == 0 and "bugs" not in lenses.completed(store.read_runs(world.config, "alm", limit=99))
    for number in range(1, 10, 2):
        record(number, "tests", "gate-failed", "test command failed")
        record(number + 1, "bugs", "skipped", lenses.PROPOSER_SKIP + "nothing")
    assert brake.trigger(store.read_runs(world.config, "alm", limit=99))["reason"] == "stalled"


def test_a_real_proof_runs_through_the_whole_pipeline(hunting, monkeypatch):
    """The fixture's proof stub is off: the change goes through the real gate check with real pytest runs."""
    monkeypatch.setattr(gates, "prove", REAL_PROVE)
    repository = hunting.repos["alm"]
    (repository / "src/sample/__init__.py").write_text("# Add the pair.\ndef add(left, right):\n    return left - right\n")
    git(repository, "commit", "-qam", "Break add")
    git(repository, "push", "-q", "origin", "main")
    python = repository / ".venv/bin/python"
    python.unlink()
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)

    def edit(worktree):
        module = worktree / "src/sample/__init__.py"
        module.write_text(module.read_text().replace("left - right", "left + right"))
        (worktree / "tests").mkdir()
        (worktree / "tests/test_add.py").write_text("from sample import add\n\n\ndef test_add():\n    assert add(2, 1) == 3\n")

    hunting.edit = edit
    stub = process.RUNNER

    def runner(arguments, *, cwd=None, input=None, timeout=None, env=None):
        text = " ".join(map(str, arguments))
        if "pytest.main" in text:
            return subprocess.run(arguments, cwd=cwd, env=env, capture_output=True, text=True)
        if "/bin/pytest" in text:
            return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=cwd, env=env, capture_output=True, text=True)
        return stub(arguments, cwd=cwd, input=input, timeout=timeout, env=env)

    monkeypatch.setattr(process, "RUNNER", runner)
    row = run.run(hunting.config, repo="alm", lens="bugs")["rows"][0]
    assert row["outcome"] == "merged", row["reason"]
    assert "tests.test_add::test_add fails on the original code" in hunting.bodies[0]


REAL_PROVE = gates.prove
