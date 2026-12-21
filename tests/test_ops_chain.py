"""The jobs after the backup: one at a time, in order, whatever happens to one of them."""

from types import SimpleNamespace

import pytest
from ops_fixtures import make_cfg

from metalm_ops import chain, cli, doctor, status
from metalm_ops.config import ConfigError


class Launchd:
    """launchctl for a few agents: each job runs `lasts` seconds once started."""

    def __init__(self, lasts, refuses=()):
        self.lasts, self.refuses = lasts, refuses
        self.now, self.began, self.runs, self.log = 0.0, {}, dict.fromkeys(lasts, 4), []

    def sleep(self, seconds):
        self.now += seconds

    def running(self, label):
        return label in self.began and self.now < self.began[label] + self.lasts[label]

    def __call__(self, argv, cwd=None):
        verb, label = argv[1], argv[-1].rsplit("/", 1)[-1]
        if label not in self.lasts:
            return 113, "Could not find service"
        if verb == "kickstart":
            if label in self.refuses:
                return 37, "Operation already in progress"
            self.log.append((label, self.now, [other for other in self.lasts if self.running(other)]))
            self.began[label] = self.now
            self.runs[label] += 1
            return 0, ""
        fresh = label in self.began and self.now < self.began[label] + 1  # launchd's moment between start and "running"
        state = "xpcproxy" if fresh else "running" if self.running(label) else "not running"
        return 0, f"\tstate = {state}\n\truns = {self.runs[label]}\n\tlast exit code = 0\n"


@pytest.fixture
def launchd(monkeypatch):
    def make(lasts, **kw):
        fake = Launchd(lasts, **kw)
        monkeypatch.setattr(status, "RUNNER", fake)
        return fake

    return make


def go(tmp_path, fake, then):
    return chain.run(make_cfg(tmp_path, then=then), sleep=fake.sleep, clock=lambda: fake.now)


@pytest.mark.cuj(
    "The nightly backup ends and the owner's other nightly jobs (`metalm_ops.chain.run`) run one after another, in the order of ops.toml `[backup] then`."
)
def test_each_job_waits_for_the_one_before(tmp_path, launchd):
    fake = launchd({"a": 30, "b": 8, "long": 9000})
    done = go(tmp_path, fake, ["a", "b", "long"])
    assert [(row.label, row.ok) for row in done] == [("a", True), ("b", True), ("long", True)]
    assert [(label, busy) for label, _, busy in fake.log] == [("a", []), ("b", []), ("long", [])]
    assert fake.now < 60 and done[-1].detail == "started"  # nothing follows the last one


def test_one_that_is_missing_or_will_not_start_does_not_stop_the_rest(tmp_path, launchd):
    fake = launchd({"b": 5, "c": 5}, refuses=("b",))
    done = go(tmp_path, fake, ["gone", "b", "c"])
    assert [row.ok for row in done] == [False, False, True]
    assert done[0].detail == "not loaded" and "would not start" in done[1].detail


def test_a_job_that_overruns_is_left_running_and_the_next_one_starts(tmp_path, launchd):
    fake = launchd({"stuck": 10**6, "b": 5})
    done = go(tmp_path, fake, ["stuck", "b"])
    assert [row.ok for row in done] == [False, True] and "still running after 90 min" in done[0].detail


def test_a_job_already_running_is_waited_for_not_started_twice(tmp_path, launchd):
    fake = launchd({"a": 20, "b": 5})
    fake.began["a"] = 0.0
    done = go(tmp_path, fake, ["a", "b"])
    assert [row.ok for row in done] == [True, True] and [label for label, *_ in fake.log] == ["b"]


def test_the_verb_lists_without_starting_and_exits_1_on_a_job_that_did_not_run(tmp_path, launchd, monkeypatch, capsys):
    fake = launchd({"a": 1})
    monkeypatch.setattr(cli, "load", lambda path=None: make_cfg(tmp_path, databases=[], then=["a"]))
    assert cli.main(["chain", "--dry-run"]) == 0 and fake.log == [] and "a" in capsys.readouterr().out
    monkeypatch.setattr(cli, "load", lambda path=None: make_cfg(tmp_path, databases=[], then=["gone"]))
    assert cli.main(["chain"]) == 1 and "FAIL gone: not loaded" in capsys.readouterr().out


@pytest.mark.parametrize(
    "then, dry_run, exit_code, expected",
    [
        ([], True, 0, "no jobs follow the backup\nnext: metalm-ops chain\n"),
        (["a"], True, 0, "a\nnext: metalm-ops chain\n"),
        ([], False, 0, "no jobs follow the backup\nnext: metalm-ops status\n"),
        (["a"], False, 0, "ok   a: started\nnext: metalm-ops status\n"),
        (["gone"], False, 1, "FAIL gone: not loaded\nnext: metalm-ops doctor\n"),
    ],
)
def test_chain_command_preserves_text_and_exit(tmp_path, launchd, monkeypatch, capsys, then, dry_run, exit_code, expected):
    fake = launchd({"a": 1})
    cfg = make_cfg(tmp_path, databases=[], then=then)
    monkeypatch.setattr(cli, "load", lambda path: cfg)
    assert cli.main(["chain"] + (["--dry-run"] if dry_run else [])) == exit_code
    captured = capsys.readouterr()
    assert captured.out == expected
    assert captured.err == ""
    assert [label for label, *_ in fake.log] == ([] if dry_run or then != ["a"] else ["a"])


def test_doctor_names_a_follower_that_is_missing_or_still_has_an_hour(tmp_path, launchd, monkeypatch):
    launchd({"a": 1})
    monkeypatch.setenv("HOME", str(tmp_path))
    agents = tmp_path / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / "a.plist").write_bytes(__import__("plistlib").dumps({"Label": "a", "StartCalendarInterval": {"Hour": 20}}))
    found = {f.name: f for f in doctor.check(make_cfg(tmp_path, then=["a", "gone"])) if f.name.startswith("after the backup")}
    assert not found["after the backup: gone"].ok and found["after the backup: a"].ok
    assert not found["after the backup: a has no hour"].ok


def test_doctor_follower_findings_preserve_order_and_repairs(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = make_cfg(tmp_path, databases=[], then=["a", "gone", "b"])
    agents = tmp_path / "Library" / "LaunchAgents"
    queried, scheduled = [], []

    def agent(label):
        queried.append(label)
        return SimpleNamespace(level=status.RED if label == "gone" else status.GREEN, detail=f"{label} state")

    def has_own_time(path):
        scheduled.append(path)
        return path.name == "a.plist"

    monkeypatch.setattr(status, "agent", agent)
    monkeypatch.setattr(doctor.schedule, "has_own_time", has_own_time)
    assert doctor._backup_follower_checks(cfg) == [
        doctor.Finding("after the backup: a", True, "a state", f"install its plist, then launchctl bootstrap gui/$(id -u) {agents / 'a.plist'}"),
        doctor.Finding("after the backup: a has no hour", False, "it would run twice a day", f"remove its schedule from {agents / 'a.plist'} and reload it"),
        doctor.Finding("after the backup: gone", False, "gone state", f"install its plist, then launchctl bootstrap gui/$(id -u) {agents / 'gone.plist'}"),
        doctor.Finding("after the backup: b", True, "b state", f"install its plist, then launchctl bootstrap gui/$(id -u) {agents / 'b.plist'}"),
    ]
    assert queried == ["a", "gone", "b"]
    assert scheduled == [agents / "a.plist", agents / "b.plist"]


@pytest.mark.parametrize("bad", [["a", "a"], ["a b"], [3]])
def test_then_must_be_labels_each_once(tmp_path, bad):
    with pytest.raises(ConfigError, match="backup.then"):
        make_cfg(tmp_path, then=bad)
