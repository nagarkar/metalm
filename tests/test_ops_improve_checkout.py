"""Live checkouts follow origin/main without touching the owner's uncommitted files (real git, temporary repositories)."""

import subprocess
from pathlib import Path

import pytest

from metalm_ops import cli, status
from metalm_ops.config import Repo, parse
from metalm_ops.improve import checkout, run


def git(path: Path, *arguments: str) -> str:
    return subprocess.run(["git", "-C", str(path), *arguments], check=True, capture_output=True, text=True).stdout.strip()


def commit(path: Path, files: dict[str, str], message: str = "change") -> None:
    for name, text in files.items():
        (path / name).write_text(text)
        git(path, "add", "-f", name)
    git(path, "commit", "-qm", message)


@pytest.fixture
def make(tmp_path, monkeypatch):
    """make(name) -> (live checkout, push): `push({file: text})` lands a commit on that repository's origin/main."""
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def build(name: str = "alm"):
        origin, writer, live = (tmp_path / f"{name}{suffix}" for suffix in (".git", "-writer", ""))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(writer)], check=True, capture_output=True)
        git(writer, "switch", "-qc", "main")
        commit(writer, {"code.py": "one = 1\n", "SKILL.md": "skill\n", ".gitignore": ".env\n"})
        git(writer, "push", "-q", "origin", "main")
        subprocess.run(["git", "clone", "-q", str(origin), str(live)], check=True)

        def push(files: dict[str, str]) -> None:
            commit(writer, files)
            git(writer, "push", "-q", "origin", "main")

        return live, push

    return build


def snapshot(path: Path) -> tuple:
    files = {str(f.relative_to(path)): f.read_text() for f in path.rglob("*") if f.is_file() and ".git" not in f.relative_to(path).parts}
    return git(path, "rev-parse", "HEAD"), git(path, "branch", "--show-current"), git(path, "status", "--porcelain"), files


def test_unrelated_modified_staged_and_untracked_files_survive_an_update(make):
    live, push = make()
    push({"code.py": "one = 2\n"})
    (live / "SKILL.md").write_text("skill\nowner's line\n")
    (live / "staged.txt").write_text("staged\n")
    git(live, "add", "staged.txt")
    (live / "notes.txt").write_text("untracked\n")
    before = git(live, "status", "--porcelain")
    row = checkout.update(Repo("alm", live))
    assert row.updated and not row.attention and row.detail == "1 commit"
    assert (live / "code.py").read_text() == "one = 2\n"
    assert (live / "SKILL.md").read_text() == "skill\nowner's line\n"
    assert git(live, "status", "--porcelain") == before and not git(live, "stash", "list")


@pytest.mark.parametrize("name", ["SKILL.md", "new.txt", ".env"])
def test_an_update_that_touches_an_uncommitted_file_changes_nothing(make, name):
    """A modified file, an untracked one, and a gitignored one, which git would overwrite by default."""
    live, push = make()
    push({"code.py": "one = 2\n", name: "from upstream\n"})
    (live / name).write_text("the owner's own\n")
    before = snapshot(live)
    row = checkout.update(Repo("alm", live), "touch deployed")
    assert row.attention and not row.updated and name in row.detail
    assert snapshot(live) == before


def test_another_branch_is_reported_and_never_switched(make):
    live, push = make()
    git(live, "switch", "-qc", "owners-work")
    assert checkout.update(Repo("alm", live)).state == "current"  # nothing to miss yet, so no alert
    push({"code.py": "one = 2\n"})
    before = snapshot(live)
    row = checkout.update(Repo("alm", live))
    assert row.state == "skipped" and row.attention and "owners-work" in row.detail
    assert snapshot(live) == before


def test_unpushed_commits_on_main_are_left_alone(make):
    live, push = make()
    push({"code.py": "one = 2\n"})
    commit(live, {"local.txt": "not pushed\n"})
    before = snapshot(live)
    row = checkout.update(Repo("alm", live))
    assert row.state == "skipped" and row.attention and "not on GitHub" in row.detail
    assert snapshot(live) == before


def test_servers_restart_only_after_an_update_and_must_answer(make, monkeypatch):
    live, push = make()
    repository = Repo("alm", live, ports=(8999,))
    deploy = "echo restarted >> ../restarts"
    restarts = live.parent / "restarts"
    level = {"now": status.GREEN}
    monkeypatch.setattr(status, "health", lambda port: status.Check("health", level["now"], f"port {port}: no answer in 3 s"))
    assert checkout.update(repository, deploy).state == "current" and not restarts.exists()
    push({"code.py": "one = 2\n"})
    row = checkout.update(repository, deploy)
    assert row.updated and not row.attention and row.detail == "1 commit; deployed" and restarts.read_text() == "restarted\n"
    push({"code.py": "one = 3\n"})
    level["now"] = status.RED
    monkeypatch.setattr(checkout, "HEALTH_WAIT_S", 0.0)
    row = checkout.update(repository, deploy, sleep=lambda _: None)
    assert row.updated and row.attention and "port 8999: no answer" in row.detail
    push({"code.py": "one = 4\n"})
    row = checkout.update(repository, "echo no such agent >&2; exit 3")
    assert row.updated and row.attention and "deploy failed: no such agent" in row.detail


def test_only_a_change_the_venv_was_built_from_asks_for_a_reinstall(make):
    live, push = make()
    (live / ".venv").mkdir()
    push({"pyproject.toml": '[project]\ndependencies = ["rich"]\n'})
    row = checkout.update(Repo("alm", live))
    assert row.updated and row.attention and "reinstall its venv" in row.detail
    push({"pyproject.toml": '[project]\ndependencies = ["rich"]\n[tool.ruff]\nline-length = 99\n'})
    row = checkout.update(Repo("alm", live))
    assert row.updated and not row.attention and row.detail == "1 commit"


def test_nightly_catch_up_updates_the_rest_and_names_what_it_could_not(make, tmp_path, monkeypatch, capsys):
    made = {name: make(name) for name in ("metalm", "alm", "blm", "clm")}
    for _, push in made.values():
        push({"code.py": "one = 2\n"})
    (made["alm"][0] / "code.py").write_text("the owner's own\n")
    subprocess.run(["rm", "-rf", str(tmp_path / "blm.git")], check=True)  # its GitHub cannot be reached
    config = parse(
        {
            "label_prefix": "com.example",
            "port": 8700,
            "state_dir": str(tmp_path / "state"),
            "backup": {"local_dir": str(tmp_path / "backups")},
            "repo": [{"name": name, "path": str(live), "github": f"example/{name}"} for name, (live, _) in made.items()],
            "improve": {"repo": [{"name": name, "test": "true"} for name in made]},
        }
    )
    monkeypatch.setattr(cli, "load", lambda _: config)
    sent = []
    monkeypatch.setattr(cli, "NOTIFY", lambda title, body: sent.append(body))

    heads = {name: git(live, "rev-parse", "HEAD") for name, (live, _) in made.items()}
    assert cli.main(["improve", "update", "--dry-run", "--alert"]) == 0 and not sent
    assert "clm: would update" in capsys.readouterr().out
    assert heads == {name: git(live, "rev-parse", "HEAD") for name, (live, _) in made.items()}

    assert cli.main(["improve", "update", "--alert"]) == 0  # its own banner says it; the nightly job sends no second one
    assert len(sent) == 1 and "alm: " in sent[0] and "code.py" in sent[0] and "blm: cannot read origin/main" in sent[0] and "clm" not in sent[0]
    assert (made["clm"][0] / "code.py").read_text() == (made["metalm"][0] / "code.py").read_text() == "one = 2\n"
    assert (made["alm"][0] / "code.py").read_text() == "the owner's own\n"
    assert run.update(config)["checkouts"][-1]["name"] == "metalm"
    assert cli.main(["improve", "update"]) == 1
