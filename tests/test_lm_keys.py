"""lm-keys against a throwaway home, with Anthropic's answer faked: what it tests, what it writes, what it never shows."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import lm_keys  # noqa: E402

OLD = "sk-ant-api03-" + "o" * 30 + "OLD1"
NEW = "sk-ant-api03-" + "n" * 30 + "NEW2"
WORKSPACE = "wrkspc_01abc"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Two repos with the old key, one without any, and a worktree with its own copy."""
    for name in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    for name, text in {
        "alphalm": f"# keys\nexport ANTHROPIC_API_KEY='{OLD}'\nOTHER=1\n",
        "betalm": f"ANTHROPIC_API_KEY={OLD}",
        "gammalm": "OTHER=1\n",
    }.items():
        repo = tmp_path / "repos" / name
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / ".gitignore").write_text(".env*\n.claude/\n")
        (repo / ".env").write_text(text)
    copy = tmp_path / "repos/alphalm/.claude/worktrees/w"
    copy.mkdir(parents=True)
    (copy / ".env").write_text(f"ANTHROPIC_API_KEY={OLD}\n")
    return tmp_path


@pytest.fixture
def anthropic(monkeypatch):
    """The pairs of key and workspace it accepts; anything else is not accepted."""
    good: set[tuple[str, str]] = set()
    monkeypatch.setattr(lm_keys, "ask", lambda key, workspace: lm_keys.WORKS if (key, workspace) in good else "not accepted: invalid x-api-key")
    return good


def run(home: Path, capsys, *flags: str) -> tuple[int, str]:
    code = lm_keys.main([*flags, "--root", str(home / "repos")])
    said = capsys.readouterr()
    assert OLD not in said.out + said.err and NEW not in said.out + said.err
    return code, said.out + said.err


def env(home: Path, name: str) -> str:
    return (home / "repos" / name / ".env").read_text()


@pytest.mark.cuj("The owner has one new Anthropic key, runs lm-keys --replace once, and every repo's .env has it; a key that does not work is never written.")
def test_one_run_puts_a_working_key_in_every_repo(home, anthropic, capsys, monkeypatch):
    monkeypatch.setattr(lm_keys.getpass, "getpass", lambda _prompt: NEW + "\n")
    before = env(home, "alphalm")
    code, said = run(home, capsys)
    assert code == 1 and "…OLD1: not accepted" in said and "next: lm-keys --replace" in said

    code, said = run(home, capsys, "--replace")
    assert code == 1 and "Nothing was written" in said and env(home, "alphalm") == before

    anthropic.add((NEW, WORKSPACE))
    code, said = run(home, capsys, "--replace", "--workspace", WORKSPACE, "--dry-run")
    assert code == 0 and "would change" in said and env(home, "alphalm") == before

    code, said = run(home, capsys, "--replace", "--workspace", WORKSPACE)
    header = f"ANTHROPIC_CUSTOM_HEADERS=anthropic-workspace-id:{WORKSPACE}\n"
    assert code == 0
    assert env(home, "alphalm") == f"# keys\nexport ANTHROPIC_API_KEY={NEW}\nOTHER=1\n{header}"
    assert env(home, "betalm") == f"ANTHROPIC_API_KEY={NEW}\n{header}"
    assert env(home, "gammalm") == "OTHER=1\n"
    assert OLD in (home / "repos/alphalm/.claude/worktrees/w/.env").read_text()
    copies = sorted((home / lm_keys.BACKUPS).rglob("*.env"))
    assert before in [copy.read_text() for copy in copies] and len(copies) == 2
    assert all(copy.stat().st_mode & 0o777 == 0o600 for copy in copies)

    assert run(home, capsys)[0] == 0
    assert "nothing to do" in run(home, capsys, "--replace")[1]


def test_a_key_in_a_comment_is_found_by_its_ending_and_an_unneeded_workspace_goes(home, anthropic, capsys):
    (home / "repos/gammalm/.env").write_text(f"# ANTHROPIC_API_KEY={NEW}\n")
    (home / "repos/betalm/.env").write_text(f"ANTHROPIC_API_KEY={OLD}\nANTHROPIC_CUSTOM_HEADERS=anthropic-workspace-id:{WORKSPACE}\n")
    anthropic.add((NEW, ""))
    assert run(home, capsys, "--replace", "--ending", "NEW2")[0] == 0
    assert env(home, "betalm") == f"ANTHROPIC_API_KEY={NEW}\n"
    code, said = run(home, capsys, "--replace", "--ending", "ZZZZ")
    assert code == 1 and "0 keys" in said


def test_a_file_with_other_headers_is_named_and_left_alone(home, anthropic, capsys):
    text = f"ANTHROPIC_API_KEY={OLD}\nANTHROPIC_CUSTOM_HEADERS=x-mine:1\n# {NEW}\n"
    (home / "repos/betalm/.env").write_text(text)
    anthropic.add((NEW, ""))
    code, said = run(home, capsys, "--replace", "--ending", "NEW2", "--json")
    result = json.loads(said)
    assert code == 1 and len(result["changed"]) == 1 and "other headers" in next(iter(result["failed"].values()))
    assert env(home, "betalm") == text


@pytest.mark.parametrize("flags", [("--ending", "NEW2"), ("--replace", "--ending", "2"), ("--replace", "--workspace", "default")])
def test_a_wrong_command_line_says_what_to_run(home, capsys, flags):
    code, said = run(home, capsys, *flags)
    assert code == 1 and said.startswith("error: ") and "Run: " in said


def test_replacements_in_same_second_keep_both_backups(tmp_path, anthropic, monkeypatch):
    monkeypatch.setattr(lm_keys.time, "strftime", lambda _format: "20261205-120000")
    anthropic.update({(OLD, ""), (NEW, "")})
    path = tmp_path / "settings.env"
    original = f"ANTHROPIC_API_KEY={OLD}\n"
    path.write_text(original)

    first = lm_keys.replace({path: original}, NEW, "", tmp_path, False)
    assert first["failed"] == {}
    updated = path.read_text()
    assert updated == f"ANTHROPIC_API_KEY={NEW}\n"
    first_copies = list(Path(first["backups"]).iterdir())
    assert len(first_copies) == 1
    assert first_copies[0].read_text() == original

    second = lm_keys.replace({path: updated}, OLD, "", tmp_path, False)
    assert second["failed"] == {}
    assert path.read_text() == original
    assert first_copies[0].read_text() == original
    second_copies = list(Path(second["backups"]).iterdir())
    assert len(second_copies) == 1
    assert second_copies[0].read_text() == updated


def test_only_anthropic_s_word_on_the_key_counts_as_an_answer(monkeypatch):
    def answers(code: int):
        def urlopen(request, timeout):
            assert request.full_url.startswith("https://api.anthropic.com/") and request.get_header("X-api-key") == NEW
            raise urllib.error.HTTPError(request.full_url, code, "", {}, io.BytesIO(b'{"error": {"message": "no such key"}}'))

        monkeypatch.setattr(lm_keys.urllib.request, "urlopen", urlopen)

    answers(401)
    assert lm_keys.ask(NEW, "") == "not accepted: no such key"
    answers(529)
    with pytest.raises(lm_keys.KeysError, match="529"):
        lm_keys.ask(NEW, "")
