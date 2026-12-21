"""lm-sync between two Macs: two throwaway homes, and a fake `ssh` that runs the command in the other one."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FAKE_SSH = """#!/usr/bin/env bash
[ -f "$OTHER_HOME/asleep" ] && { echo "ssh: connect to host: Operation timed out" >&2; exit 255; }
echo "$@" >> "$OTHER_HOME/../ssh-arguments"
HOME="$OTHER_HOME" exec sh -c "${@: -1}"
"""
REPOS = "workspace/repos"


def note(scope: str, body: str) -> str:
    return f"---\nname: n\ndescription: d\nmetadata:\n  type: project\n  scope: {scope}\n---\n\n{body}\n"


class Mac:
    def __init__(self, home: Path) -> None:
        self.home, self.other = home, home  # `other` is set once both exist
        (home / REPOS).mkdir(parents=True)

    def checkout(self, name: str, ignore: str = ".env\n.env.*\n.config/\nclient_secret*\n/*.toml\n") -> Path:
        path = self.home / REPOS / name
        subprocess.run(["git", "init", "--quiet", str(path)], check=True)
        (path / ".gitignore").write_text(ignore)
        return path

    def file(self, rel: str, text: str) -> Path:
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def env(self, text: str, repo: str = "podlm") -> Path:
        return self.file(f"{REPOS}/{repo}/.env", text)

    def notes(self, project: str = "-podlm") -> Path:
        encoded = "".join(c if c.isalnum() or c == "-" else "-" for c in str(self.home / REPOS))
        path = self.home / ".claude/projects" / (encoded + project) / "memory"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def sync(self, *flags: str) -> dict:
        result = self.run("--json", *flags)
        assert result.stdout, result.stderr
        found = json.loads(result.stdout)
        assert found["other_mac_error"] == "", found["other_mac_error"]
        return found["other_mac"]

    def run(self, *flags: str) -> subprocess.CompletedProcess[str]:
        bin_folder = self.home.parent / "bin"
        env = {**os.environ, "HOME": str(self.home), "OTHER_HOME": str(self.other.home), "PATH": f"{bin_folder}:{os.environ['PATH']}"}
        return subprocess.run([str(ROOT / "bin/lm-sync"), *flags], check=False, capture_output=True, text=True, env=env)

    def files(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.home)): p.read_bytes() for p in self.home.rglob("*") if p.is_file() and ".git/" not in str(p)}


@pytest.fixture
def macs(tmp_path: Path) -> tuple[Mac, Mac]:
    (tmp_path / "bin").mkdir()
    for name, text in (("ssh", FAKE_SSH), ("gh", "#!/bin/sh\necho '[]'\n")):
        (tmp_path / "bin" / name).write_text(text)
        (tmp_path / "bin" / name).chmod(0o755)
    here, there = Mac(tmp_path / "imac"), Mac(tmp_path / "mini")
    here.other, there.other = there, here
    for mac in (here, there):
        mac.checkout("podlm")
    return here, there


@pytest.mark.cuj("The owner changes keys, config and notes on one Mac, runs lm-sync on the other, and carries on there; nothing was copied by hand.")
def test_one_run_carries_what_changed_on_either_mac(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("A_KEY=one\nB_KEY=two\n")
    there.env("# mine\nA_KEY=one\n")
    here.file(f"{REPOS}/podlm/config.toml", "model = 1\n")
    here.file(f"{REPOS}/podlm/.config/client_secret.json", "{}")
    here.file(".podlm/gmail_token.json", '{"refresh_token": "r"}')
    (here.notes() / "cuts.md").write_text(note("shared", "cut at pauses"))
    (here.notes() / "MEMORY.md").write_text("# Memory index\n\n## Shared\n\n- [Cuts](cuts.md) — pauses\n\n## This Mac only\n\n- [Drive](drive.md) — X6\n")
    (here.notes() / "drive.md").write_text(note("this-mac", "the drive"))
    here.sync()
    assert (there.home / REPOS / "podlm/.env").read_text() == "# mine\nA_KEY=one\nB_KEY=two\n"
    assert (there.home / REPOS / "podlm/config.toml").read_text() == "model = 1\n"
    assert (there.home / REPOS / "podlm/.config/client_secret.json").exists()
    assert (there.notes() / "cuts.md").read_text() == note("shared", "cut at pauses")
    assert (there.notes() / "MEMORY.md").read_text() == "# Memory index\n\n## Shared\n\n- [Cuts](cuts.md) — pauses\n"
    assert not (there.notes() / "drive.md").exists()
    token = there.home / ".podlm/gmail_token.json"
    assert stat.S_IMODE(token.stat().st_mode) == 0o600

    # Now the other Mac changes things, and the command is run from there.
    there.env("# mine\nA_KEY=new\nB_KEY=two\n")
    (there.notes() / "cuts.md").write_text(note("shared", "cut at true pauses"))
    result = there.sync()
    assert {row["what"] for row in result["copied_there"]} == {"changed"} and result["copied_here"] == [] and result["to_settle"] == []
    assert (here.home / REPOS / "podlm/.env").read_text() == "A_KEY=new\nB_KEY=two\n"
    assert "true pauses" in (here.notes() / "cuts.md").read_text()
    assert "- [Drive](drive.md) — X6" in (here.notes() / "MEMORY.md").read_text()

    again = here.sync()
    assert again["copied_here"] == again["copied_there"] == again["to_settle"] == []


def test_settings_of_one_mac_stay_there(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("X_DB=relative.sqlite\nX_PORT=8785\nFOLDER_ROOT=/Volumes/Drive/x\nPAGE=https://mac.tail1.ts.net:1\nX_KEY=/abc+def\n")
    here.file(f"{REPOS}/podlm/paths.toml", 'root = "/Volumes/Drive"\n')
    here.file(f"{REPOS}/podlm/ops.toml", "live = true\n")
    here.sync()
    assert (there.home / REPOS / "podlm/.env").read_text() == "X_KEY=/abc+def\n"
    assert not list((there.home / REPOS / "podlm").glob("*.toml"))


def test_an_item_changed_on_both_macs_waits_for_the_owner(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("A_KEY=one\n")
    here.sync()
    here.env("A_KEY=mine\n")
    there.env("A_KEY=yours\n")
    result = here.sync()
    [row] = result["to_settle"]
    assert row["id"] == f"{REPOS}/podlm/.env#A_KEY" and result["copied_here"] == result["copied_there"] == []
    assert "A_KEY=mine" in (here.home / REPOS / "podlm/.env").read_text() and "A_KEY=yours" in (there.home / REPOS / "podlm/.env").read_text()
    assert here.sync()["to_settle"] == [row]  # a second run does not settle it by itself

    here.sync("--take", "there", row["id"])
    assert (here.home / REPOS / "podlm/.env").read_text() == "A_KEY=yours\n"
    [saved] = (here.home / ".local/state/metalm/sync-backups").rglob(".env")
    assert saved.read_text() == "A_KEY=mine\n" and stat.S_IMODE(saved.stat().st_mode) == 0o600


def test_two_different_values_on_the_first_run_are_both_kept(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("A_KEY=mine\n")
    there.env("A_KEY=yours\n")
    assert len(here.sync()["to_settle"]) == 1


def test_a_removed_note_is_removed_there_and_a_removed_key_comes_back(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("A_KEY=one\n")
    for name in ("old", "kept"):
        (here.notes() / f"{name}.md").write_text(note("shared", name))
    (here.notes() / "MEMORY.md").write_text("# Memory index\n\n## Shared\n\n- [Old](old.md) — o\n- [Kept](kept.md) — k\n")
    here.sync()
    (here.notes() / "old.md").unlink()
    (here.notes() / "MEMORY.md").write_text("# Memory index\n\n## Shared\n\n- [Kept](kept.md) — k\n")
    here.env("")
    here.sync()
    assert sorted(p.name for p in there.notes().iterdir()) == ["MEMORY.md", "kept.md"]
    assert "old.md" not in (there.notes() / "MEMORY.md").read_text()
    assert list((there.home / ".local/state/metalm/sync-backups").rglob("old.md"))
    assert (here.home / REPOS / "podlm/.env").read_text() == "A_KEY=one\n"


def test_a_lost_notes_folder_is_filled_again_not_taken_as_a_clean_out(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    (here.notes() / "a.md").write_text(note("shared", "a"))
    (here.notes() / "MEMORY.md").write_text("# Memory index\n\n## Shared\n\n- [A](a.md) — a\n")
    here.sync()
    for path in there.notes().iterdir():
        path.unlink()
    here.sync()
    assert (here.notes() / "a.md").exists() and (there.notes() / "a.md").exists()


def test_a_note_labelled_for_one_mac_there_is_not_replaced(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    (here.notes() / "a.md").write_text(note("shared", "a"))
    (there.notes() / "a.md").write_text(note("this-mac", "private"))
    assert [(row["id"], row["take"]) for row in here.sync()["to_settle"]] == [("note:-podlm/a.md", False)]
    assert "the same scope" in here.run().stdout
    assert "private" in (there.notes() / "a.md").read_text()


def test_a_sign_in_each_mac_renews_is_the_same_sign_in(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.file(".podlm/gmail_token.json", '{"refresh_token": "r", "token": "1", "expiry": "noon"}')
    there.file(".podlm/gmail_token.json", '{"refresh_token": "r", "token": "2", "expiry": "one"}')
    result = here.sync()
    assert result["to_settle"] == result["copied_here"] == result["copied_there"] == []


def test_a_key_is_not_written_where_git_would_pick_it_up(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("A_KEY=one\n")
    (there.home / REPOS / "podlm/.gitignore").write_text("")
    result = here.run("--json")
    [row] = json.loads(result.stdout)["other_mac"]["failed"]
    assert result.returncode == 1 and "git does not ignore it" in row["why"]
    assert not (there.home / REPOS / "podlm/.env").exists()


def test_a_repo_the_other_mac_does_not_have_gets_nothing(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.checkout("extralm")
    here.env("A_KEY=one\n", "extralm")
    assert here.sync()["copied_there"] == []
    assert not (there.home / REPOS / "extralm").exists()


def test_dry_run_writes_nothing_on_either_mac(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("A_KEY=one\n")
    there.env("B_KEY=two\n")
    before = here.files(), there.files()
    result = here.run("--dry-run")
    assert "would be added there: podlm/.env A_KEY" in result.stdout and "would be added here: podlm/.env B_KEY" in result.stdout
    assert (here.files(), there.files()) == before


def test_dry_run_does_not_populate_python_cache(macs: tuple[Mac, Mac], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Source: cli.md#output-and-errors: a dry run writes nothing, including Python import caches."""
    here, there = macs
    here.env("A_KEY=one\n")
    there.env("B_KEY=two\n")
    cache = tmp_path / "python-cache"
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(cache))
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)

    result = here.run("--dry-run")

    assert result.returncode == 0, result.stderr
    assert "would be added there: podlm/.env A_KEY" in result.stdout
    assert "would be added here: podlm/.env B_KEY" in result.stdout
    assert not cache.exists()


def test_no_value_is_printed_or_put_on_a_command_line(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("A_KEY=hushhush\nC_KEY='spread\nout-hush'\n")
    there.env("A_KEY=hushhush-too\nB_KEY=hushhush3\n")
    for flags in (("--dry-run",), ("--json",), ()):
        result = here.run(*flags)
        assert "hush" not in result.stdout + result.stderr
    assert "hush" not in (here.home.parent / "ssh-arguments").read_text()
    assert "hush" not in (here.home / ".local/state/metalm/lm-sync.json").read_text()


def test_work_that_is_only_on_the_other_mac_is_named(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    (there.home / REPOS / "podlm/draft.txt").write_text("draft\n")
    assert here.sync()["unfinished_there"] == {"podlm": ["2 untracked files"]}


def test_a_sleeping_mac_is_an_error_with_the_way_around_it(macs: tuple[Mac, Mac]) -> None:
    here, there = macs
    here.env("A_KEY=one\n")
    (there.home / "asleep").touch()
    result = here.run()
    assert result.returncode == 1 and "Operation timed out" in result.stderr and "--repos-only" in result.stderr
    assert "2 repos" in result.stdout or "1 repo" in result.stdout


def test_an_unknown_id_is_an_error(macs: tuple[Mac, Mac]) -> None:
    here, _ = macs
    result = here.run("--take", "here", "nothing")
    assert result.returncode == 1 and "nothing" in result.stderr
    assert here.run("--take", "left", "x").returncode == 1


def test_the_other_mac_cannot_name_a_place_outside(macs: tuple[Mac, Mac], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import lm_sync_other_mac

    here, _ = macs
    new = {"value": "x", "index": ""}
    outside = [".zshrc", ".ssh/config", f"{REPOS}/podlm/../../../.zshrc", "/etc/x", f"{REPOS}/podlm/README.md", "note:-podlm/../../x.md", "note:/MEMORY.md"]
    failed = lm_sync_other_mac.apply(here.home, REPOS, [{"key": key, "new": new, "expected": None} for key in outside], {})
    assert sorted(failed) == sorted(outside)


def test_the_repo_placement_file_travels_and_the_mac_name_stays(macs: tuple[Mac, Mac]) -> None:
    """metalm_ops.hosts: hosts.toml is carried between the Macs, mac.toml never is."""
    here, there = macs
    here.file(f"{REPOS}/podlm/hosts.toml", 'macs = ["imac", "mini"]\n')
    here.file(f"{REPOS}/podlm/mac.toml", 'name = "imac"\n')
    here.sync()
    assert (there.home / REPOS / "podlm/hosts.toml").read_text() == 'macs = ["imac", "mini"]\n'
    assert not (there.home / REPOS / "podlm/mac.toml").exists()
