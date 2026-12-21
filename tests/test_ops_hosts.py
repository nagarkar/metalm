"""Which Mac runs each repo (metalm_ops.hosts): the files, and the dashboard and doctor rows built on them."""

from __future__ import annotations

from pathlib import Path

import pytest

from metalm_ops import hosts, status

HOSTS = """
macs = ["imac", "mini"]
[default]
primary = "imac"
secondary = "mini"
[repo.robolm]
primary = "mini"
secondary = "imac"
"""
LOADED = '{\n\t"LastExitStatus" = 0;\n\t"PID" = 42;\n};\n'


def checkout(this_mac: str | None) -> Path:
    folder = hosts.CHECKOUT
    (folder / hosts.HOSTS_FILE).write_text(HOSTS)
    if this_mac:
        (folder / hosts.MAC_FILE).write_text(f'name = "{this_mac}"\n')
    return folder


def test_a_listed_repo_runs_on_its_primary_and_the_rest_on_the_default() -> None:
    placed = hosts.load(checkout("imac"))
    assert placed.primary("robolm") == "mini" and placed.primary("tradelm") == "imac"
    assert placed.runs_here("robolm") is False and placed.runs_here("tradelm") is True


def test_a_mac_without_its_name_does_not_guess() -> None:
    assert hosts.load(checkout(None)).runs_here("robolm") is None


def test_no_hosts_file_means_nothing_is_placed() -> None:
    assert hosts.load() is None


@pytest.mark.parametrize("filename", [hosts.HOSTS_FILE, hosts.MAC_FILE])
def test_configuration_directory_is_reported_as_a_red_check(filename: str) -> None:
    path = checkout("imac") / filename
    path.unlink()
    path.mkdir()

    row, placed = status.hosts_row()

    assert row.check == "hosts.toml"
    assert row.level == status.RED
    assert str(path) in row.detail
    assert placed is None


@pytest.mark.parametrize(
    "text, message",
    [
        ('macs = ["imac"]\n[default]\nprimary = "mini"\n', "primary must be one of"),
        ('macs = ["imac", "mini"]\n[default]\nprimary = "imac"\nsecondary = "imac"\n', "secondary must be another"),
        ('macs = ["imac", "mini"]\n', "[default] is required"),
        ('macs = ["imac", "mini"]\n[default]\nprimary = "imac"\n[repo.x]\nprimary = "imac"\nhost = "a"\n', "unknown key host"),
    ],
)
def test_a_wrong_hosts_file_names_the_key(text: str, message: str) -> None:
    with pytest.raises(hosts.HostsError, match=message.replace("[", r"\[")):
        hosts.parse(__import__("tomllib").loads(text))


def test_a_mac_name_not_in_the_list_is_an_error() -> None:
    (hosts.CHECKOUT / hosts.HOSTS_FILE).write_text(HOSTS)
    (hosts.CHECKOUT / hosts.MAC_FILE).write_text('name = "laptop"\n')
    with pytest.raises(hosts.HostsError, match="not in hosts.toml"):
        hosts.load()


def test_an_agent_of_a_repo_on_the_other_mac_is_checked_there_over_ssh(monkeypatch: pytest.MonkeyPatch) -> None:
    checkout("imac")
    calls = []

    def run(argv, cwd):
        calls.append(argv)
        return (0, LOADED) if argv[0] == "ssh" else (113, "Could not find service")

    monkeypatch.setattr(status, "RUNNER", run)
    rows = status.placed_agents("robolm", ("com.x.robolm.chassis",), hosts.load())
    assert rows == [status.Check("agent com.x.robolm.chassis on mini", status.GREEN, "loaded, running (pid 42)")]
    assert calls[0][-2:] == [hosts.OTHER_MAC, "/bin/launchctl list com.x.robolm.chassis"]


def test_an_agent_loaded_on_both_macs_is_amber_here(monkeypatch: pytest.MonkeyPatch) -> None:
    checkout("imac")
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: (0, LOADED))
    _, here = status.placed_agents("robolm", ("com.x.robolm.chassis",), hosts.load())
    assert here.level == status.AMBER and "unload it here" in here.detail


def test_an_asleep_other_mac_is_amber_not_not_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    checkout("imac")
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: (255, "ssh: connect to host: Operation timed out") if argv[0] == "ssh" else (113, ""))
    [row] = status.placed_agents("robolm", ("com.x.robolm.chassis",), hosts.load())
    assert row.level == status.AMBER and "does not answer" in row.detail


def test_a_repo_on_this_mac_is_checked_here(monkeypatch: pytest.MonkeyPatch) -> None:
    checkout("mini")
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: (0, LOADED) if argv[0] == "/bin/launchctl" else (1, ""))
    assert status.placed_agents("robolm", ("com.x.a",), hosts.load())[0].check == "agent com.x.a"


def test_the_dashboard_row_names_this_mac_and_the_repos_elsewhere() -> None:
    checkout("imac")
    row, _ = status.hosts_row()
    assert row == status.Check("hosts.toml", status.GREEN, "this Mac is imac; on another Mac: robolm")


def test_doctor_names_an_agent_still_on_the_wrong_mac_without_alerting(monkeypatch: pytest.MonkeyPatch) -> None:
    from metalm_ops import doctor
    from metalm_ops.config import Repo

    checkout("imac")
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: (0, LOADED))
    cfg = type("Cfg", (), {"repos": (Repo("robolm", Path("/x"), agents=("com.x.robolm.chassis",)),)})()
    found = doctor.host_checks(cfg)
    assert [f.name for f in found] == ["hosts.toml", "agent com.x.robolm.chassis on mini", "agent com.x.robolm.chassis on imac"]
    assert not doctor.failed(found) and found[-1].ok is False
