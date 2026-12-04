"""lm-pr-review end to end, with a stand-in for `gh` that answers from a file and records what it was asked.

The shapes (marker comments, a neutral Bugbot check, the usage-limit comment) are GitHub's answers for real pull requests.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_lm_sync import git

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
tool = importlib.import_module("lm_pr_review")

URL = "https://github.com/someone/somelm/pull/7"
NEWEST, OLDER = "a" * 40, "b" * 40
FINDING = (
    "### Seek lands on the next clip\n\n**Medium Severity**\n\n<!-- DESCRIPTION START -->\nA `Vec<String>` seek is never cancelled.\n"
    "<!-- DESCRIPTION END -->\n\n<!-- LOCATIONS START\nplayer.ts#L1\nLOCATIONS END -->\n<details>\n<summary>More</summary>folded</details>"
)
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
arguments = sys.argv[1:]
with open(here + "/asked", "a") as file:
    file.write(json.dumps(arguments) + "\\n")
if arguments[:2] == ["pr", "view"]:
    print(json.dumps({"url": "%s"}))
elif any("resolveReviewThread" in one for one in arguments):
    if os.path.exists(here + "/resolve-fails"):
        sys.exit("HTTP 502")
    print(json.dumps({"data": {"resolveReviewThread": {"thread": {"isResolved": True}}}}))
elif any("addPullRequestReviewThreadReply" in one for one in arguments):
    print(json.dumps({"data": {"addPullRequestReviewThreadReply": {"comment": {"url": "%s#r1"}}}}))
else:
    answers = json.load(open(here + "/answers"))
    answer = answers.pop(0) if len(answers) > 1 else answers[0]
    json.dump(answers, open(here + "/answers", "w"))
    if answer is None:
        sys.exit("connection reset")
    print(json.dumps({"data": {"repository": {"pullRequest": answer}}}))
""" % (URL, URL)


def check(name: str, conclusion: str | None, started: str = "2026-12-01T10:00:00Z") -> dict[str, Any]:
    status = "COMPLETED" if conclusion else "IN_PROGRESS"
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion, "startedAt": started, "checkSuite": None}


def said(body: str, commit: str | None = None, author: str = "cursor") -> dict[str, Any]:
    return {"author": {"login": author}, "body": body, "commit": {"oid": commit}}


def thread(number: int, resolved: bool = False) -> dict[str, Any]:
    comments = {"nodes": [{"databaseId": number, "author": {"login": "cursor"}, "body": FINDING}]}
    return {"id": f"T{number}", "isResolved": resolved, "isOutdated": False, "path": "player.ts", "line": 12, "comments": comments}


def pull(checks: list[dict[str, Any]], **changed: Any) -> dict[str, Any]:
    complete = {"hasNextPage": False}
    rollup = {"contexts": {"pageInfo": complete, "nodes": checks}} if checks else None
    return {
        "url": URL,
        "title": "A change",
        "state": changed.get("state", "OPEN"),
        "mergeable": changed.get("mergeable", "MERGEABLE"),
        "headRefOid": changed.get("newest", NEWEST),
        "headRefName": "feat/x",
        "reviewThreads": {"pageInfo": complete, "nodes": changed.get("threads", [])},
        "comments": {"nodes": changed.get("comments", [])},
        "reviews": {"nodes": changed.get("reviews", [])},
        "commits": {"nodes": [{"commit": {"oid": NEWEST, "statusCheckRollup": rollup}}]},
    }


class FakeGitHub:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def answers(self, *answers: dict[str, Any] | None) -> None:
        (self.folder / "answers").write_text(json.dumps(answers))

    def asked(self, text: str) -> list[list[str]]:
        lines = (self.folder / "asked").read_text().splitlines()
        return [json.loads(line) for line in lines if text in line]


@pytest.fixture
def github(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "gh").write_text(FAKE_GH)
    (folder / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    return FakeGitHub(folder)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Time that passes only when the tool sleeps."""
    now = [0.0]
    monkeypatch.setattr(tool.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(tool.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return now


def board(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, dict[str, Any]]:
    code = tool.main([*arguments, "--json"])
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.cuj("An agent waits for a pull request's review, sees each open finding, answers it, and is told when nothing is open.")
def test_wait_then_answer_then_clear(github: FakeGitHub, clock: list[float], capsys: pytest.CaptureFixture[str]) -> None:
    found = pull(
        [check("Cursor Bugbot", "NEUTRAL")], threads=[thread(41), thread(40, resolved=True)], reviews=[said("<!-- BUGBOT_REVIEW -->\n1 issue", NEWEST)]
    )
    github.answers(pull([check("Cursor Bugbot", None)]), found)
    code, seen = board(capsys, "wait", "7")
    assert code == 1 and clock[0] == tool.POLL_SECONDS
    assert seen["bugbot"] == "reviewed"
    assert [one["id"] for one in seen["threads"]] == [41]
    text = seen["threads"][0]["comments"][0]["text"]
    assert "`Vec<String>` seek is never cancelled" in text and "LOCATIONS" not in text and "folded" not in text

    # Text that gh would read as a file or a number when sent as a typed field.
    code, done = board(capsys, "answer", URL, "41", "--body", '@x says "fixed" in `abc`')
    assert code == 0 and done["resolved"] and done["open_threads"] == []
    reply = github.asked("addPullRequestReviewThreadReply")[0]
    assert reply[reply.index('body=@x says "fixed" in `abc`') - 1] == "-f" and "thread=T41" in reply
    assert "thread=T41" in github.asked("resolveReviewThread")[0]

    github.answers(pull([check("Cursor Bugbot", "SUCCESS")], threads=[thread(41, resolved=True)]))
    code, seen = board(capsys, "status", URL)
    assert code == 0 and seen["clear"]


def test_wait_does_not_trust_the_moment_after_a_push(github: FakeGitHub, clock: list[float], capsys: pytest.CaptureFixture[str]) -> None:
    """Source: PR authorllm#594, where a loop ended on the other checks before Bugbot's had been created."""
    github.answers(
        pull([]), pull([check("docs", "SUCCESS")]), pull([check("docs", "SUCCESS"), check("Cursor Bugbot", None)]), pull([check("Cursor Bugbot", "SUCCESS")])
    )
    code, seen = board(capsys, "wait", URL)
    assert code == 0 and clock[0] == 3 * tool.POLL_SECONDS and seen["bugbot"] == "reviewed"


def test_a_repo_without_bugbot_settles(github: FakeGitHub, clock: list[float], capsys: pytest.CaptureFixture[str]) -> None:
    github.answers(pull([check("tests", "SUCCESS")]))
    code, seen = board(capsys, "wait", URL)
    assert code == 0 and seen["bugbot"] == "absent" and clock[0] >= tool.SETTLE_SECONDS


def test_a_review_of_an_older_commit_or_a_usage_limit_is_not_a_review(github: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
    """Source: PR podlm#144: the check finished neutral because Cursor's usage limit stopped it."""
    old = [said("<!-- BUGBOT_REVIEW -->\nno new issues", OLDER)]
    github.answers(pull([check("Cursor Bugbot", "NEUTRAL")], reviews=old))
    assert board(capsys, "status", URL)[1]["bugbot"] == "did not review: no review on this commit"
    github.answers(pull([check("Cursor Bugbot", "NEUTRAL")], reviews=old, comments=[said("<h3>Bugbot couldn't run - usage limit reached</h3>")]))
    code, seen = board(capsys, "status", URL)
    assert code == 0 and seen["bugbot"] == "did not review: Cursor usage limit" and "another way" in seen["next"]


def test_failures_conflicts_and_reruns(github: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
    github.answers(pull([check("tests", "TIMED_OUT"), {"__typename": "StatusContext", "context": "ci", "state": "SUCCESS", "createdAt": "2026"}]))
    code, seen = board(capsys, "status", URL)
    assert code == 1 and seen["checks"] == {"ci": "pass", "tests": "timed_out"} and "gh pr checks" in seen["next"]
    github.answers(pull([check("tests", "SUCCESS", "2026-12-01T11"), check("tests", "FAILURE", "2026-12-01T10")]))
    assert board(capsys, "status", URL)[0] == 0
    github.answers(pull([check("tests", "SUCCESS")], mergeable="CONFLICTING"))
    assert board(capsys, "status", URL)[0] == 1


def test_wait_rides_out_a_dropped_connection_and_gives_up_in_the_end(github: FakeGitHub, clock: list[float], capsys: pytest.CaptureFixture[str]) -> None:
    github.answers(None, None, pull([check("Cursor Bugbot", "SUCCESS")]))
    assert board(capsys, "wait", URL)[0] == 0
    github.answers(None)
    assert tool.main(["wait", URL]) == 1
    assert capsys.readouterr().err.startswith("error: gh api: connection reset")
    github.answers(pull([check("tests", None)]))
    assert tool.main(["wait", URL, "--timeout", "2"]) == 1
    assert "still pending after 2 min: tests" in capsys.readouterr().err


def test_a_commit_that_is_only_here_counts_as_open(
    github: FakeGitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = tmp_path / "somelm"
    checkout.mkdir()
    git(checkout, "init", "-q", "-b", "feat/x")
    git(checkout, "remote", "add", "origin", "https://github.com/someone/somelm.git")
    commits = []
    for name in ("one", "two"):
        git(checkout, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", name)
        commits.append(subprocess.run(["git", "rev-parse", "HEAD"], check=True, cwd=checkout, capture_output=True, text=True).stdout.strip())
    monkeypatch.chdir(checkout)
    github.answers(pull([check("Cursor Bugbot", "SUCCESS")], newest=commits[0]))
    code, seen = board(capsys, "status")
    assert code == 1 and seen["unpushed"] == commits[1] and seen["next"].startswith("git push")
    github.answers(pull([check("Cursor Bugbot", "SUCCESS")], newest=commits[1]))
    assert board(capsys, "status")[0] == 0


def test_answer_posts_nothing_it_should_not(github: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
    github.answers(pull([check("tests", "SUCCESS")], threads=[thread(41)]))
    assert tool.main(["answer", URL, "41", "--body", "x", "--dry-run"]) == 0
    assert "would reply" in capsys.readouterr().out
    assert tool.main(["answer", URL, "99", "--body", "x"]) == 1
    assert "no open thread 99" in capsys.readouterr().err
    assert tool.main(["answer", URL, "41", "--body", " "]) == 1
    assert not github.asked("addPullRequestReviewThreadReply")
    assert tool.main(["answer", URL, "41", "--body", "x", "--keep-open"]) == 0
    assert not github.asked("resolveReviewThread")
    (github.folder / "resolve-fails").touch()
    assert tool.main(["answer", URL, "41", "--body", "x"]) == 1
    assert "the reply is posted" in capsys.readouterr().err


def test_help_names_an_example_and_a_usage_error_exits_one(capsys: pytest.CaptureFixture[str]) -> None:
    """Source: cli.md: every leaf has an example; a usage error exits 1 and names the fix."""
    for verb in ("status", "wait", "answer"):
        done = subprocess.run([str(ROOT / "bin/lm-pr-review"), verb, "--help"], check=True, capture_output=True, text=True)
        assert f"example: lm-pr-review {verb}" in done.stdout
    assert tool.main(["merge"]) == 1
    assert capsys.readouterr().err.startswith("error: ")
