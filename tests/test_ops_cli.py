"""The metalm-ops surface, doctor's wake rule, the plists and the nightly job script.

Sources: cli.md#tests-that-hold-the-surface, scheduling.md#launchd-job-safeguards
(clean run silent, failures named once, a killed run says so; wake 1-30 min
before the job), and the owner's 03:30 rule in metalm_ops.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from metalm_ops import cli, doctor, schedule, status
from ops_fixtures import make_cfg

ROOT = Path(__file__).resolve().parents[1]


def leaves():
    return [(g, v) for g, v in cli.LEAVES]


@pytest.mark.parametrize("words", [["backup", "run"], ["improve", "status"], ["schedule", "print", "backup"]])
@pytest.mark.parametrize("position", [0, 1, 2])
def test_global_options_at_each_command_level(words, position):
    """Source: cli.md#declare-and-launch: global options work anywhere on the line."""
    options = ["--json", "--config", "alternate.toml"]
    args = cli.build_parser().parse_args(words[:position] + options + words[position:])
    assert args.leaf == tuple(words[:2])
    assert args.json is True
    assert args.config == Path("alternate.toml")


@pytest.mark.parametrize("group, verb", leaves())
def test_every_leaf_has_description_and_example(capsys, group, verb):
    assert cli.main(["help", group] + ([verb] if verb else [])) == 0
    out = capsys.readouterr().out
    assert cli.LEAVES[(group, verb)][0] in " ".join(out.split()) and "example: metalm-ops" in out.replace('eval "$(metalm-ops', "example: metalm-ops")


@pytest.mark.parametrize(
    "verb, options, expected",
    [
        ("run", [], {"repo": None, "lens": None, "dry_run": False, "no_pr": False}),
        (
            "run",
            ["--repo", "alm", "--lens", "modularity", "--dry-run"],
            {"repo": "alm", "lens": "modularity", "dry_run": True, "no_pr": False},
        ),
        ("run", ["--no-pr"], {"dry_run": False, "no_pr": True}),
        ("labels", ["--repo", "alm", "--dry-run"], {"repo": "alm", "dry_run": True}),
        ("signals", ["--repo", "alm", "--timings"], {"repo": "alm", "timings": True}),
        (
            "status",
            ["--repo", "alm", "--wait-merge", "5", "--since", "2026-12-01"],
            {"repo": "alm", "wait_merge": 5, "since": "2026-12-01"},
        ),
        (
            "update",
            ["--repo", "alm", "--dry-run", "--alert"],
            {"repo": "alm", "dry_run": True, "alert": True},
        ),
        (
            "unbrake",
            ["--repo", "alm", "--why", "resume it", "--dry-run"],
            {"repo": "alm", "why": "resume it", "dry_run": True},
        ),
    ],
)
def test_improve_parser_preserves_options(verb, options, expected):
    args = cli.build_parser().parse_args(["improve", verb, *options])
    assert args.leaf == ("improve", verb)
    assert {name: getattr(args, name) for name in expected} == expected


@pytest.mark.parametrize(
    "words",
    [
        ["unbrake", "--why", "resume it"],
        ["unbrake", "--repo", "alm"],
        ["run", "--dry-run", "--no-pr"],
        ["labels", "--timings"],
    ],
)
def test_improve_parser_preserves_argument_constraints(words):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["improve", *words])
    assert exc.value.code == 2


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize("ok", [False, True])
@pytest.mark.parametrize(
    "row, expected",
    [
        ({}, "\n"),
        (
            {
                "repo": "alm",
                "started": " now\n ",
                "lens": "modularity",
                "outcome": "proposed",
                "pr_url": "https://example.test/pr/1",
                "reason": " ready ",
                "title": "Extract formatter",
                "body": "First line\nSecond line",
                "D": 0,
                "T": 2,
                "today": 1,
                "overdue": 0,
                "due": True,
                "diff_stat": "one file changed",
                "finding": "complexity",
                "tokens_in": 10,
                "tokens_cached": 2,
                "tokens_out": 3,
                "brake_error": "unavailable",
                "gates": {"tests": True, "lint": False},
            },
            "alm now modularity proposed https://example.test/pr/1 ready\n"
            "Extract formatter\nFirst line\nSecond line\n"
            "D=0 T=2 today=1 overdue=0 due=True\n"
            "one file changed\n"
            "finding: complexity; proposer tokens in=10 cached=2 out=3\n"
            "brake failed: unavailable\ngates: tests=True, lint=False\n",
        ),
    ],
)
def test_improve_run_row_output(tmp_path, capsys, monkeypatch, row, expected, ok, json_output):
    """Run records retain text details, JSON contents and success/failure exits."""
    cfg = make_cfg(tmp_path, databases=[])
    board = {"ok": ok, "rows": [row]}
    monkeypatch.setattr(cli, "load", lambda path: cfg)

    def run(config, **kwargs):
        assert config is cfg
        assert kwargs == {"repo": "alm", "dry_run": True, "no_pr": False, "lens": None}
        return board

    monkeypatch.setattr(cli.improve, "run", run)
    argv = ["improve", "run", "--repo", "alm", "--dry-run"] + (["--json"] if json_output else [])
    assert cli.main(argv) == (0 if ok else 1)
    captured = capsys.readouterr()
    assert captured.err == ""
    if json_output:
        assert json.loads(captured.out) == board
    else:
        assert captured.out == expected


@pytest.mark.parametrize("ok", [False, True])
@pytest.mark.parametrize(
    "words, target, expected",
    [
        (
            ["run", "--no-pr", "--lens", "modularity"],
            "run",
            {"repo": "alm", "dry_run": False, "no_pr": True, "lens": "modularity"},
        ),
        (["labels", "--dry-run"], "labels", {"repo": "alm", "dry_run": True}),
        (["signals", "--timings"], "signals_board", {"repo": "alm", "timings": True}),
        (
            ["unbrake", "--why", "resume it", "--dry-run"],
            "unbrake",
            {"repo": "alm", "why": "resume it", "dry_run": True},
        ),
        (
            ["status", "--wait-merge", "5", "--since", "2026-12-01"],
            "wait_merge",
            {"minutes": 5, "since": "2026-12-01", "repo": "alm"},
        ),
        (["status"], "status", {"repo": "alm"}),
    ],
)
def test_improve_commands_preserve_execution(tmp_path, capsys, monkeypatch, words, target, expected, ok):
    """Improvement commands retain operation arguments, result boards and exit codes."""
    from metalm_ops.improve import brake

    cfg = make_cfg(tmp_path, databases=[])
    board = {"ok": ok, "next": "review the result"}
    calls = []
    monkeypatch.setattr(cli, "load", lambda path: cfg)

    def execute(config, **kwargs):
        assert config is cfg
        calls.append(kwargs)
        return board

    module = brake if target == "unbrake" else cli.improve
    monkeypatch.setattr(module, target, execute)
    assert cli.main(["improve", *words, "--repo", "alm", "--json"]) == (0 if ok else 1)
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == board
    assert calls == [expected]


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize(
    "board, expected, exit_code",
    [
        ({}, "\n", 0),
        (
            {
                "ok": False,
                "merged": [{"finished": "now", "repo": "alm", "lens": "modularity", "pr_url": "url", "title": "title", "finding": "size"}],
                "reason": "finished waiting",
                "repos": [{"name": "alm", "brake": True, "D": 1, "T": 2, "today": 0, "overdue": 3}, {"name": "blm"}],
                "rows": [{"repo": "alm", "outcome": "skipped"}],
                "hunt": {"target": 75, "used": 20, "allowed": 25, "hunts": 2, "stopped": "quota"},
                "usage": {"calls": 3, "codex_calls": 9, "review_cost_usd": 1.25},
                "caps": {"runs": 4},
                "next": "review",
            },
            "now alm modularity url title size\nfinished waiting\n"
            "alm: braked D=1 T=2 today=0 overdue=3\nblm: not braked D= T= today= overdue=\n"
            "alm   skipped\n"
            "bug hunts: target 75% of the weekly Codex quota; 20% of the week used, 25% planned by now; 2 hunts this slot, stopped: quota\n"
            "usage: 3 calls; review cost $1.25\ncaps: runs=4\nnext: review\n",
            1,
        ),
        (
            {
                "repos": [
                    {
                        "name": "alm",
                        "files": 2,
                        "counts": {"docs": 1},
                        "timings": "cached",
                        "errors": "unreadable file",
                        "findings": [{"signal": "docs", "lenses": ["documentation"], "path": "src/a.py", "start_line": 3, "detail": "missing docstring"}],
                    },
                    {"name": "blm", "files": 0, "counts": {}, "errors": [], "findings": []},
                ],
            },
            "alm: 2 files; docs=1; timings: cached; errors: unreadable file\n"
            "  docs        documentation      src/a.py:3 missing docstring\nblm: 0 files; \n",
            0,
        ),
        (
            {"reason": "not a merge report", "hunt": {"used": None}, "usage": {"codex_calls": 2}},
            "bug hunts: target ?% of the weekly Codex quota; quota not read; a hunt may run\nusage: 2 calls; review cost $0.00\n",
            0,
        ),
    ],
)
def test_improve_board_output(tmp_path, capsys, monkeypatch, board, expected, exit_code, json_output):
    """Aggregate improvement results retain text order, JSON contents and exit codes."""
    cfg = make_cfg(tmp_path, databases=[])
    monkeypatch.setattr(cli, "load", lambda path: cfg)

    def collect(config, *, repo):
        assert config is cfg and repo == "alm"
        return board

    monkeypatch.setattr(cli.improve, "status", collect)
    assert cli.main(["improve", "status", "--repo", "alm"] + (["--json"] if json_output else [])) == exit_code
    captured = capsys.readouterr()
    assert captured.err == ""
    if json_output:
        assert json.loads(captured.out) == board
    else:
        assert captured.out == expected


def test_help_lists_every_leaf(capsys):
    cli.main(["help"])
    out = capsys.readouterr().out
    for g, v in leaves():
        assert (f"{g} {v}" if v else g) in out


def test_skill_names_every_leaf():
    skill = (ROOT / ".claude" / "skills" / "metalm" / "SKILL.md").read_text()
    for g, v in leaves():
        assert f"metalm-ops {g}" + (f" {v}" if v else "") in skill


@pytest.mark.parametrize("argv", [["nonsense"], ["backup", "run", "--bogus"], ["help", "nonsense"], ["schedule", "print", "nightly"]])
def test_usage_error_exits_1(argv, capsys):
    assert cli.main(argv) == 1


def test_missing_config_names_fix(tmp_path, capsys):
    assert cli.main(["status", "--config", str(tmp_path / "ops.toml")]) == 1
    assert "Copy ops.example.toml" in capsys.readouterr().err


def write_config(tmp_path) -> Path:
    db = tmp_path / "data" / "store.sqlite"
    from ops_fixtures import make_db

    make_db(db)
    path = tmp_path / "ops.toml"
    path.write_text(
        f'label_prefix = "com.example"\nport = 8700\nstate_dir = "{tmp_path / "state"}"\n[backup]\nlocal_dir = "{tmp_path / "backups"}"\n'
        f'[[database]]\nrepo = "alm"\nname = "store"\npath = "{db}"\n'
    )
    return path


def test_backup_run_json_board(tmp_path, capsys):
    cfg = write_config(tmp_path)
    assert cli.main(["backup", "run", "--json", "--config", str(cfg)]) == 0
    board = json.loads(capsys.readouterr().out)
    assert board["ok"] and board["next"] == "metalm-ops backup offsite"


@pytest.mark.parametrize("verb", ["run", "offsite", "init"])
@pytest.mark.parametrize("ok", [True, False])
def test_backup_commands_preserve_results_and_arguments(tmp_path, capsys, monkeypatch, verb, ok):
    """Backup commands preserve arguments, JSON boards and success/failure exits."""
    cfg = make_cfg(tmp_path, databases=[])
    monkeypatch.setattr(cli, "load", lambda path: cfg)
    results = {
        "run": {"ok": ok, "items": [{"ok": ok, "repo": "alm", "name": "store", "detail": "copy result"}], "dir": "backups"},
        "offsite": [{"ok": ok, "kind": "upload", "detail": "upload result"}],
        "init": {"ok": ok, "detail": "init result"},
    }
    expected = {
        "run": {**results["run"], "next": "metalm-ops backup offsite" if ok else "metalm-ops doctor"},
        "offsite": {"rows": results["offsite"], "ok": ok, "next": "metalm-ops status"},
        "init": {**results["init"], "next": "metalm-ops backup offsite"},
    }
    calls = []

    def execute(config, **kwargs):
        calls.append((config, kwargs))
        return results[verb]

    module = cli.backup if verb == "run" else cli.offsite
    monkeypatch.setattr(module, "init" if verb == "init" else "run", execute)
    argv = ["backup", verb, "--json"]
    kwargs = {}
    if verb != "init":
        argv.append("--dry-run")
        kwargs["dry_run"] = True
    if verb == "offsite":
        argv.append("--check")
        kwargs["force_check"] = True
    assert cli.main(argv) == (0 if ok else 1)
    captured = capsys.readouterr()
    assert json.loads(captured.out) == expected[verb]
    assert captured.err == ""
    assert calls == [(cfg, kwargs)]


def test_status_alerts_once_on_red(tmp_path, capsys, monkeypatch):
    cfg = write_config(tmp_path)
    sent = []
    monkeypatch.setattr(cli, "NOTIFY", lambda title, body: sent.append((title, body)))
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: (113, "not loaded"))
    assert cli.main(["status", "--alert", "--json", "--config", str(cfg)]) == 0
    board = json.loads(capsys.readouterr().out)
    assert board["level"] == "red" and "next" in board
    assert len(sent) == 1 and "alm: backup store: no copy yet (red until the first one)" in sent[0][1]


def test_status_without_alert_sends_nothing(tmp_path, capsys, monkeypatch):
    cfg = write_config(tmp_path)
    monkeypatch.setattr(cli, "NOTIFY", lambda *a: pytest.fail("alerted"))
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: (113, ""))
    assert cli.main(["status", "--config", str(cfg)]) == 0


def test_completion_loads_in_bash_and_offers_subverb(tmp_path):
    script = tmp_path / "c.sh"
    script.write_text(cli.completion_script() + 'COMP_WORDS=(metalm-ops backup o); COMP_CWORD=2; _metalm_ops; echo "${COMPREPLY[@]}"\n')
    out = subprocess.run(["/bin/bash", str(script)], capture_output=True, text=True, check=True).stdout.split()
    assert out == ["offsite"]


@pytest.mark.parametrize(
    "wakes, ok",
    [
        ("  wakeorpoweron at 3:25AM every day", True),
        ("  wakepoweron at 3:00AM every day", True),
        ("  wakeorpoweron at 2:59AM every day", False),
        ("  wakeorpoweron at 3:30AM every day", False),
        ("  wakeorpoweron at 3:25PM every day", False),
        ("", False),
    ],
)
def test_wake_must_fall_1_to_30_minutes_before(wakes, ok):
    assert doctor.wake_covers((3, 30), doctor.wake_times(wakes)) is ok


def test_backup_plist_runs_at_0330_and_holds_no_owner_details(tmp_path):
    cfg = make_cfg(tmp_path)
    text = schedule.render(cfg, "backup", checkout=Path("/repo"))
    plist = plistlib.loads(text.encode())
    assert plist["Label"] == "com.example.metalm.backup"
    assert plist["StartCalendarInterval"] == {"Hour": 3, "Minute": 30}
    assert plist["ProgramArguments"] == ["/bin/bash", "/repo/scripts/nightly-backup.sh"]
    path = tmp_path / "p.plist"
    path.write_text(text)
    assert schedule.start_time(path) == (3, 30)
    for name in ("backup", "serve"):
        template = (ROOT / "src" / "metalm_ops" / "templates" / f"{name}.plist").read_text()
        assert "@LABEL@" in template and "nagarkar" not in template and "/Users/" not in template


@pytest.mark.parametrize("job", schedule.JOBS)
def test_plist_paths_round_trip_xml_characters(job):
    """Configured filesystem paths must survive launch-agent XML rendering."""
    root = Path("audit/Research & Development <archive>")
    cfg = make_cfg(root, databases=[])
    checkout = root / "metalm"
    plist = plistlib.loads(schedule.render(cfg, job, checkout=checkout).encode())
    assert any(argument.startswith(str(checkout) + "/") for argument in plist["ProgramArguments"])
    assert Path(plist["StandardOutPath"]).parent == cfg.state_dir / "logs"
    assert Path(plist["StandardErrorPath"]).parent == cfg.state_dir / "logs"


@pytest.mark.parametrize("component", ["checkout", "state", "destination"])
def test_install_command_preserves_shell_characters_in_paths(tmp_path, monkeypatch, component):
    """Source: cli.md#setup-and-doctor: the printed fix must work with configured paths."""
    root = tmp_path / "Research & O'Brien"
    checkout = (root if component == "checkout" else tmp_path) / "checkout"
    configuration = make_cfg(root if component == "state" else tmp_path, databases=[])
    destination = (root if component == "destination" else tmp_path) / "agent.plist"
    checkout.mkdir(parents=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    launcher = checkout / "metalm-ops.sh"
    launcher.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    launcher.chmod(0o755)
    monkeypatch.setattr(schedule, "CHECKOUT", checkout)
    monkeypatch.setattr(schedule, "installed_path", lambda configuration, job: destination)
    command = 'launchctl() { printf "%s\\n" "$@"; }\n' + schedule.install_command(configuration, "backup")
    result = subprocess.run(["/bin/bash", "-c", command], cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert (configuration.state_dir / "logs").is_dir()
    assert destination.read_text().splitlines() == ["schedule", "print", "backup"]
    assert result.stdout.splitlines() == ["bootstrap", f"gui/{os.getuid()}", str(destination)]


@pytest.mark.parametrize("job", schedule.JOBS)
def test_install_command_creates_missing_destination_directory(tmp_path, monkeypatch, job):
    """Source: cli.md#setup-and-doctor: installation works before LaunchAgents exists."""
    cfg = make_cfg(tmp_path, databases=[])
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    launcher = checkout / "metalm-ops.sh"
    launcher.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    launcher.chmod(0o755)
    destination = tmp_path / "New User" / "Library" / "LaunchAgents" / f"{job}.plist"
    assert not destination.parent.exists()
    monkeypatch.setattr(schedule, "CHECKOUT", checkout)
    monkeypatch.setattr(schedule, "installed_path", lambda configuration, selected: destination)
    command = 'launchctl() { printf "%s\\n" "$@"; }\n' + schedule.install_command(cfg, job)
    result = subprocess.run(["/bin/bash", "-c", command], cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert (cfg.state_dir / "logs").is_dir()
    assert destination.read_text().splitlines() == ["schedule", "print", job]
    assert result.stdout.splitlines() == ["bootstrap", f"gui/{os.getuid()}", str(destination)]


def test_serve_plist_keeps_alive(tmp_path):
    plist = plistlib.loads(schedule.render(make_cfg(tmp_path), "serve", checkout=Path("/repo")).encode())
    assert plist["KeepAlive"] is True and plist["ProgramArguments"] == ["/repo/metalm-ops.sh", "serve"]


# The nightly job script, run as a copy in a stand-in checkout whose CLI is a stub.


def stand_in(tmp_path, fail: set[str], sleep_in: str = "") -> tuple[Path, dict]:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "nightly-backup.sh", repo / "scripts" / "nightly-backup.sh")
    cases = "".join(f'  "{v}") exit 3;;\n' for v in fail)
    sleeper = f'  "{sleep_in}") sleep 30;;\n' if sleep_in else ""
    (repo / "metalm-ops.sh").write_text(f'#!/bin/bash\necho "$*" >> "{tmp_path}/calls"\ncase "$*" in\n{cases}{sleeper}esac\nexit 0\n')
    (repo / "metalm-ops.sh").chmod(0o755)
    notify = tmp_path / "notify"
    notify.write_text(f'#!/bin/bash\necho "$*" >> "{tmp_path}/alerts"\n')
    notify.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path / "home"), "METALM_NOTIFY_CMD": str(notify), "METALM_CAFFEINATED": "1"}
    return repo, env


def test_nightly_clean_run_is_silent(tmp_path):
    repo, env = stand_in(tmp_path, set())
    subprocess.run(["/bin/bash", str(repo / "scripts" / "nightly-backup.sh")], env=env, check=True)
    assert (tmp_path / "calls").read_text().splitlines() == ["doctor", "backup run", "backup offsite", "improve update --alert", "status --alert", "chain"]
    assert not (tmp_path / "alerts").exists()
    assert len(list((tmp_path / "home" / ".local" / "state" / "metalm" / "ops" / "logs").glob("backup-*.log"))) == 1


def test_nightly_failures_named_once_rest_still_run(tmp_path):
    repo, env = stand_in(tmp_path, {"doctor", "backup offsite"})
    subprocess.run(["/bin/bash", str(repo / "scripts" / "nightly-backup.sh")], env=env, check=True)
    assert len((tmp_path / "calls").read_text().splitlines()) == 6
    alerts = (tmp_path / "alerts").read_text().splitlines()
    assert len(alerts) == 1 and "failed: doctor, off-site." in alerts[0]


def test_nightly_backup_alert_goes_out_before_the_other_jobs(tmp_path):
    repo, env = stand_in(tmp_path, {"backup run", "chain"})
    subprocess.run(["/bin/bash", str(repo / "scripts" / "nightly-backup.sh")], env=env, check=True)
    alerts = (tmp_path / "alerts").read_text().splitlines()
    assert ["local copies." in alerts[0], "jobs after the backup." in alerts[1], len(alerts)] == [True, True, 2]


def test_nightly_killed_run_says_so(tmp_path):
    repo, env = stand_in(tmp_path, set(), sleep_in="backup offsite")
    proc = subprocess.Popen(["/bin/bash", str(repo / "scripts" / "nightly-backup.sh")], env=env)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and "backup offsite" not in ((tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""):
        time.sleep(0.05)
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=40)
    assert "the run itself" in (tmp_path / "alerts").read_text()
