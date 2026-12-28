"""superlm-loops end to end, through bin/superlm-loops, against throwaway home folders.

The store Mac is a second home folder; a stand-in `ssh` on PATH runs the remote command there, as sshd would (from
the home folder, with a bare PATH), and refuses the connection while a `down` file exists.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FAKE_SSH = """#!/usr/bin/env python3
import os, subprocess, sys
arguments = sys.argv[1:]
while arguments[0].startswith("-"):
    arguments = arguments[2:] if arguments[0] == "-o" else arguments[1:]
host, command = arguments[0], " ".join(arguments[1:])
here = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(here + "/down"):
    sys.exit("ssh: connect to host " + host + " port 22: Connection refused")
home = here + "/store-home"
with open(here + "/calls", "a") as file:
    file.write(command + "\\n")
environment = {"HOME": home, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
sys.exit(subprocess.run(["/bin/sh", "-c", command], cwd=home, env=environment).returncode)
"""


class Mac:
    def __init__(self, home: Path, path: str) -> None:
        self.home = home
        self.path = path

    def run(self, *argv: str) -> subprocess.CompletedProcess[str]:
        env = {"HOME": str(self.home), "PATH": self.path}
        return subprocess.run([str(ROOT / "bin/superlm-loops"), *argv], check=False, capture_output=True, text=True, env=env)

    def items(self, *argv: str) -> list[dict]:
        done = self.run("list", "--json", *argv)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    @property
    def outbox(self) -> Path:
        return self.home / ".local/state/superlm/loops-outbox.jsonl"


@pytest.fixture
def mini(tmp_path: Path) -> Mac:
    home = tmp_path / "fakebin/store-home"
    (home / ".local/bin").mkdir(parents=True)
    os.symlink(ROOT / "bin/superlm-loops", home / ".local/bin/superlm-loops")
    return Mac(home, "/usr/bin:/bin")


@pytest.fixture
def imac(tmp_path: Path, mini: Mac) -> Mac:
    fakebin = tmp_path / "fakebin"
    (fakebin / "ssh").write_text(FAKE_SSH)
    (fakebin / "ssh").chmod(0o755)
    home = tmp_path / "imac-home"
    (home / ".config/superlm").mkdir(parents=True)
    (home / ".config/superlm/loops.ini").write_text("[loops]\nstore_host = lm-other-mac\n")
    return Mac(home, f"{fakebin}:/usr/bin:/bin")


ADD = ("add", "--repo", "podlm", "--key", "prospect-42-reply-m1", "--kind", "waiting", "--title", "Guest replied")


@pytest.mark.cuj("A job adds an open loop, updates it, and closes it; `list` shows it open, then not, and `--all` shows how it closed.")
def test_add_update_close(mini: Mac) -> None:
    assert mini.run(*ADD, "--link", "http://studio/p/42", "--ping").stdout.startswith("added:")
    assert mini.run(*ADD[:-1], "Guest replied twice", "--do", "Answer them").stdout.startswith("updated:")
    [item] = mini.items()
    assert (item["title"], item["do"], item["link"], item["ping"], item["closed"]) == (
        "Guest replied twice",
        "Answer them",
        "",
        True,
        None,
    )  # the first add asked for the ping
    assert "Guest replied twice" in mini.run("list").stdout

    closed = mini.run("close", "--repo", "podlm", "--key", "prospect-42-reply-m1", "--reason", "drop", "--by", "owner")
    assert closed.returncode == 0 and closed.stdout.startswith("closed:")
    assert mini.items() == []
    [item] = mini.items("--all")
    assert (item["reason"], item["closed_by"]) == ("drop", "owner") and item["closed"]
    assert mini.run("close", "--repo", "podlm", "--key", "no-such").stdout.startswith("unchanged:")


def test_a_closed_key_stays_closed(mini: Mac) -> None:
    mini.run(*ADD)
    mini.run("close", "--repo", "podlm", "--key", "prospect-42-reply-m1")
    again = mini.run(*ADD[:-1], "Guest replied again")
    assert again.returncode == 0 and again.stdout.startswith("unchanged:")
    [item] = mini.items("--all")
    assert item["title"] == "Guest replied" and item["reason"] == "done"


def test_same_key_in_another_repo_is_another_item_and_list_filters_by_repo(mini: Mac) -> None:
    mini.run(*ADD)
    mini.run("add", "--repo", "authorlm", "--key", "prospect-42-reply-m1", "--kind", "session", "--title", "Step 3")
    assert len(mini.items()) == 2
    assert [item["repo"] for item in mini.items("--repo", "authorlm")] == ["authorlm"]


@pytest.mark.cuj("A session on the iMac adds an open loop; it is on the mini's list, and the iMac lists and closes it over ssh.")
def test_the_imac_writes_and_reads_the_minis_store(imac: Mac, mini: Mac) -> None:
    assert imac.run(*ADD).stdout.startswith("added:")
    assert not (imac.home / ".local/state/superlm/loops.db").exists()
    assert [item["key"] for item in mini.items()] == ["prospect-42-reply-m1"]
    assert [item["key"] for item in imac.items()] == ["prospect-42-reply-m1"]
    assert imac.run("close", "--repo", "podlm", "--key", "prospect-42-reply-m1").stdout.startswith("closed:")
    assert mini.items() == []


@pytest.mark.cuj("The mini is asleep: an iMac write goes to the outbox without failing, doctor says so, and the next call sends it.")
def test_outbox_when_the_mini_cannot_be_reached(imac: Mac, mini: Mac, tmp_path: Path) -> None:
    (tmp_path / "fakebin/down").touch()
    queued = imac.run(*ADD)
    assert queued.returncode == 0 and queued.stdout.startswith("queued:")
    assert "Connection refused" in queued.stderr
    closing = imac.run("close", "--repo", "podlm", "--key", "prospect-42-reply-m1")
    assert closing.returncode == 0
    assert len(imac.outbox.read_text().splitlines()) == 2
    assert "Connection refused" in (imac.home / ".local/state/superlm/loops.log").read_text()

    doctor = imac.run("doctor")
    assert doctor.returncode == 1 and "2 writes wait" in doctor.stdout and "does not answer" in doctor.stdout
    assert imac.run("list").returncode == 1

    (tmp_path / "fakebin/down").unlink()
    later = imac.run(*ADD[:4], "other-event", *ADD[5:])
    assert later.returncode == 0 and later.stdout.startswith("added:")
    assert not imac.outbox.exists()
    keys = {item["key"]: item["closed"] for item in mini.items("--all")}
    assert keys["other-event"] is None and keys["prospect-42-reply-m1"]  # sent in order: added, then closed
    doctor = imac.run("doctor", "--json")
    assert doctor.returncode == 0 and json.loads(doctor.stdout)["open"] == 1


def test_a_broken_store_queues_on_the_mini_too(mini: Mac) -> None:
    store = mini.home / ".local/state/superlm/loops.db"
    store.parent.mkdir(parents=True)
    store.write_text("not a database")
    done = mini.run(*ADD)
    assert done.returncode == 0 and done.stdout.startswith("queued:")
    assert mini.run("doctor").returncode == 1
    store.unlink()
    assert mini.run("doctor").returncode == 0  # the doctor's own flush sent it
    assert len(mini.items()) == 1


def test_bad_arguments_are_the_callers_mistake(mini: Mac) -> None:
    done = mini.run("add", "--repo", "podlm", "--key", "k", "--kind", "later", "--title", "T")
    assert done.returncode == 2 and "invalid choice" in done.stderr


def run_together(mac: Mac, calls: list[tuple[str, ...]]) -> list[subprocess.CompletedProcess[str]]:
    env = {"HOME": str(mac.home), "PATH": mac.path}
    started = [subprocess.Popen([str(ROOT / "bin/superlm-loops"), *call], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env) for call in calls]
    return [subprocess.CompletedProcess(p.args, p.wait(), *p.communicate()) for p in started]


def test_first_adds_of_one_key_at_once_make_one_item_and_queue_nothing(mini: Mac) -> None:
    done = run_together(mini, [ADD] * 8)
    assert all(d.returncode == 0 for d in done)
    assert sorted(d.stdout.split(":")[0] for d in done) == ["added"] + ["updated"] * 7
    assert len(mini.items()) == 1 and not mini.outbox.exists()


def test_writes_queued_at_once_while_the_mini_is_down_all_arrive(imac: Mac, mini: Mac, tmp_path: Path) -> None:
    count = 4
    (tmp_path / "fakebin/down").touch()
    calls = [("add", "--repo", "podlm", "--key", f"k{n}", "--kind", "waiting", "--title", f"T{n}") for n in range(count)]
    assert all(d.returncode == 0 for d in run_together(imac, calls))
    assert len(imac.outbox.read_text().splitlines()) == count
    (tmp_path / "fakebin/down").unlink()
    assert imac.run("doctor").returncode == 0
    assert sorted(item["key"] for item in mini.items()) == [f"k{n}" for n in range(count)]


def test_an_unreadable_outbox_line_is_set_aside_and_holds_up_nothing(mini: Mac) -> None:
    mini.outbox.parent.mkdir(parents=True)
    queued = json.dumps({"argv": list(ADD), "queued": "2026-12-19T00:00:00Z", "reason": "test"})
    mini.outbox.write_text('{"argv": ["add", "--re\n' + queued + "\n")
    doctor = mini.run("doctor")
    assert doctor.returncode == 0 and "set aside" in doctor.stdout
    assert [item["key"] for item in mini.items()] == ["prospect-42-reply-m1"]
    assert (mini.home / ".local/state/superlm/loops-outbox.unreadable").read_text() == '{"argv": ["add", "--re\n'


def test_unreadable_settings_queue_writes_instead_of_using_this_macs_store(imac: Mac, mini: Mac) -> None:
    (imac.home / ".config/superlm/loops.ini").write_text("[loops\nstore_host = lm-other-mac\n")
    done = imac.run(*ADD)
    assert done.returncode == 0 and done.stdout.startswith("queued:") and "unreadable" in done.stderr
    assert not (imac.home / ".local/state/superlm/loops.db").exists()
    doctor = imac.run("doctor")
    assert doctor.returncode == 1 and "unreadable" in doctor.stdout
    (imac.home / ".config/superlm/loops.ini").write_text("[loops]\nstore_host = lm-other-mac\n")
    assert imac.run("doctor").returncode == 0
    assert [item["key"] for item in mini.items()] == ["prospect-42-reply-m1"]


def test_settings_directory_queues_until_repaired(imac: Mac, mini: Mac) -> None:
    settings = imac.home / ".config/superlm/loops.ini"
    settings.unlink()
    settings.mkdir()
    done = imac.run(*ADD)
    assert done.returncode == 0 and done.stdout.startswith("queued:")
    assert "unreadable" in done.stderr
    assert not (imac.home / ".local/state/superlm/loops.db").exists()
    assert len(imac.outbox.read_text().splitlines()) == 1
    doctor = imac.run("doctor", "--json")
    assert doctor.returncode == 1
    report = json.loads(doctor.stdout)
    assert not report["reachable"] and report["queued"] == 1
    assert imac.run("list").returncode == 1
    settings.rmdir()
    settings.write_text("[loops]\nstore_host = lm-other-mac\n")
    assert imac.run("doctor").returncode == 0
    assert not imac.outbox.exists()
    assert [item["key"] for item in mini.items()] == ["prospect-42-reply-m1"]
    assert not (imac.home / ".local/state/superlm/loops.db").exists()


def test_non_ascii_titles_cross_ssh_under_any_locale(imac: Mac, mini: Mac) -> None:
    title = "Guest replied — Ångström 🎙"
    assert imac.run(*ADD[:-1], title).returncode == 0  # the stand-in ssh passes no LANG, as launchd and sshd often do
    assert title in imac.run("list").stdout
    assert [item["title"] for item in imac.items()] == [title]


def test_a_percent_in_the_settings_is_an_ordinary_character(imac: Mac, mini: Mac) -> None:
    (imac.home / ".config/superlm/loops.ini").write_text("[loops]\nstore_host = lm-%other\n")
    done = imac.run(*ADD)
    assert done.returncode == 0 and done.stdout.startswith("added:") and "Traceback" not in done.stderr
    assert "lm-%other" in json.loads(imac.run("doctor", "--json").stdout)["store_host"]
