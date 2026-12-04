#!/usr/bin/env python3
"""lm-pr-review: wait for a pull request's checks and review, list what is still open, and answer it.

    lm-pr-review status [PR]              the checks, whether Bugbot reviewed the newest commit, the open threads
    lm-pr-review wait [PR]                the same, once every check has finished
    lm-pr-review answer PR ID --body ...  reply in a thread and resolve it

PR is a number, a URL or a branch; left out, it is the current branch's pull request. ID is the number `status` prints
beside a thread. The tool never merges, approves or closes anything: it reports, and the agent or owner decides.

Everything is about the pull request's newest commit, because a verdict on an older one says nothing about the fix:

- `wait` always gives GitHub SETTLE_SECONDS to show the new commit and start its checks, and then wants two equal reads
  in a row. Before that, "no check is pending" can mean that none has started.
- A check that most of the repo's last merged pull requests had and that is not here yet is `not started`, which is in the
  way: GitHub has taken 9 minutes to create one. `wait` gives it LATE_SECONDS, and none when a conflict or a failed check
  is already known. Cursor's checks are never expected like this: they come at once or not at all. In a repo with fewer
  than HISTORY_NEEDED such pull requests, nothing is expected, and a check later than SETTLE_SECONDS is missed.
- A commit without any check is not clear. When the newest commit changes only docs/generated/ (the docs workflow pushes
  it, and GitHub starts no workflow for it), the checks and review of the commit before it count too, and the board says so.
- A finished Bugbot check is not a review. It also finishes, as neutral, when Cursor's usage limit stopped it. Bugbot
  counts as having reviewed when it left a review on the judged commit or its check succeeded there.
- A commit that is only in this checkout was never reviewed, so it counts as open.

Exit 0: nothing is in the way, and `blockers` is empty. Exit 1 without `error:`: something is pending, failed or open (a
draft, a closed pull request and a reviewer's request for changes too), and the board names it. Exit 1 with `error:` on
standard error: the tool could not find out. A review that Bugbot did not do does not change the exit code, since waiting
does not bring it; `bugbot` and `next` say so and the agent reviews the change another way.

Standard library and `gh` only, and it runs on Python 3.9, as lm_sync.py does.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from typing import Any

POLL_SECONDS = 20.0
SETTLE_SECONDS = 90.0
LATE_SECONDS = 15 * 60.0
CONFLICTS_SECONDS = 4.0
DEFAULT_TIMEOUT_MINUTES = 30.0
GH_TIMEOUT_SECONDS = 60
FAILED_READS_ALLOWED = 3  # in a row, while waiting: a dropped connection should not end a long wait
REMARK_CHARACTERS = 300  # on the board; --json has the whole text
HISTORY_NEEDED = 3
GENERATED_DOCS = "docs/generated/"
FILES_PER_PAGE = 300  # GitHub lists a commit's files up to this many at a time

BUGBOT_CHECK = "Cursor Bugbot"
CURSOR = "Cursor "  # how the names of all its checks begin
BUGBOT_REVIEW = "<!-- BUGBOT_REVIEW -->"
BUGBOT_STALE = "<!-- BUGBOT_REVIEW_STALE -->"
BUGBOT_LIMIT = "Bugbot couldn't run"
RESULTS = {"SUCCESS": "pass", "NEUTRAL": "skipped", "SKIPPED": "skipped"}  # any other finished result is a failure
FINE = ("pass", "skipped")
NOT_STARTED = "not started"
UNFINISHED = ("pending", NOT_STARTED)
MARKUP = re.compile(r"</?(?:h[1-6]|p|br|a|b|i|summary|details|blockquote|picture|source|img)(?:\s[^>]*)?/?>")  # never `Vec<String>` in a finding
PULL_REQUEST_URL = re.compile(r"https://[^/]+/([^/]+)/([^/]+)/pull/(\d+)")

CHECKS = """
fragment checks on Commit { oid statusCheckRollup { contexts(first: 100) {
  pageInfo { hasNextPage }
  nodes {
    __typename
    ... on CheckRun { name status conclusion startedAt checkSuite { workflowRun { event workflow { id name } } } }
    ... on StatusContext { context state createdAt }
  }
} } }
"""
QUERY = (
    """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      url title state isDraft mergeable headRefOid headRefName
      reviewThreads(first: 100) {
        pageInfo { hasNextPage }
        nodes {
          id isResolved isOutdated path line
          comments(first: 100) { pageInfo { hasNextPage } nodes { databaseId author { __typename login } body } }
        }
      }
      comments(last: 100) { pageInfo { hasPreviousPage } nodes { url author { __typename login } body } }
      reviews(last: 100) { pageInfo { hasPreviousPage } nodes { url author { __typename login } body commit { oid } } }
      latestOpinionatedReviews(first: 100) { nodes { state author { __typename login } } }
      commits(last: 2) { nodes { commit { ...checks } } }
    }
    pullRequests(first: 6, states: MERGED, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { url commits(last: 1) { nodes { commit { ...checks } } } }
    }
  }
}
"""
    + CHECKS
)
REPLY = """
mutation($thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) { comment { url } }
}
"""
RESOLVE = "mutation($thread: ID!) { resolveReviewThread(input: {threadId: $thread}) { thread { isResolved } } }"


class UserError(Exception):
    """One readable line: what is wrong, and the command that fixes it."""


class ReadError(UserError):
    """GitHub could not be read this time; `wait` tries again."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:
        raise UserError(f"{message}. Run: {self.prog} --help")


def gh(*arguments: str) -> str:
    try:
        done = subprocess.run(["gh", *arguments], check=False, capture_output=True, text=True, timeout=GH_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise UserError("gh is not installed. Run: brew install gh") from None
    except subprocess.TimeoutExpired:
        raise ReadError(f"GitHub did not answer in {GH_TIMEOUT_SECONDS} s. Run: gh auth status") from None
    if done.returncode != 0:
        raise ReadError(f"gh {arguments[0]}: {' '.join(done.stderr.split()) or 'failed'}. Run: gh auth status")
    return done.stdout


def parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise ReadError("GitHub's answer could not be read. Run: gh auth status") from None


def graphql(query: str, **variables: Any) -> dict[str, Any]:
    fields: list[str] = []
    for key, value in variables.items():
        # -F turns a value into a number and reads a file for "@name"; text a person wrote must go through -f.
        fields += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
    data: dict[str, Any] = parsed(gh("api", "graphql", "-f", f"query={query}", *fields))["data"]
    return data


def find_pull_request(given: str | None) -> tuple[str, str, int]:
    """Owner, repo and number of the pull request `given` names, or of the current branch's."""
    match = PULL_REQUEST_URL.match(given or "")
    if match is None:
        url = parsed(gh("pr", "view", *([given] if given else []), "--json", "url"))["url"]
        match = PULL_REQUEST_URL.match(url)
    if match is None:
        raise UserError(f"{given!r} is not a pull request. Run: gh pr list")
    return match[1], match[2], int(match[3])


def unpushed_commit(repo: str, branch: str, newest: str) -> str | None:
    """This checkout's commit when it is on the pull request's branch and is not the newest commit on GitHub."""

    def git(*arguments: str) -> str:
        done = subprocess.run(["git", *arguments], check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return done.stdout.strip() if done.returncode == 0 else ""

    remote = re.sub(r"\.git$", "", git("remote", "get-url", "origin"))
    if not re.search(rf"[:/]{re.escape(repo)}$", remote, re.IGNORECASE) or git("branch", "--show-current") != branch:
        return None
    here = git("rev-parse", "HEAD")
    # Not fetched yet (the docs workflow pushes to the branch too): then compare with what was last seen on GitHub.
    lacking = [f"{newest}..{here}"] if git("cat-file", "-t", newest) else [here, "--not", "--remotes=origin"]
    return here if here != newest and git("rev-list", "--max-count=1", *lacking) else None


def plain(item: dict[str, Any]) -> str:
    """A comment's words, without the hidden markers, and without the folded sections and buttons that bots add."""
    body = str(item["body"])
    patterns = [r"<!-- LOCATIONS START.*?LOCATIONS END -->", r"<!--.*?-->"]
    if is_bot(item):
        patterns += [r"<details>.*?</details>", r"<div>.*?</div>", r"<su[bp]>.*?</su[bp]>"]
    for pattern in patterns:
        body = re.sub(pattern, "", body, flags=re.DOTALL)
    return re.sub(r"\n\s*\n+", "\n", MARKUP.sub("", body)).strip()


def is_bot(item: dict[str, Any]) -> bool:
    return (item["author"] or {}).get("__typename") == "Bot"


def login(item: dict[str, Any]) -> str:
    return str((item["author"] or {}).get("login", "ghost"))


def contexts_of(commit: dict[str, Any]) -> list[dict[str, Any]]:
    rollup = commit["statusCheckRollup"]
    return list(rollup["contexts"]["nodes"]) if rollup else []


def read_checks(contexts: list[dict[str, Any]]) -> dict[str, str]:
    """The newest run of each check: `pending`, `pass`, `skipped`, or GitHub's word for what went wrong."""
    newest: dict[tuple[str, ...], tuple[str, str]] = {}
    for item in contexts:
        if item["__typename"] == "StatusContext":
            key, started, state = (item["context"], "status"), item["createdAt"] or "", item["state"]
            result = "pending" if state in ("PENDING", "EXPECTED") else state
        else:
            # One workflow started by a push and by the pull request is two checks: the one must not hide the other.
            run = (item["checkSuite"] or {}).get("workflowRun") or {}
            workflow = run.get("workflow") or {}
            name = f"{workflow['name']} / {item['name']}" if workflow else item["name"]
            key = (name, "run", workflow.get("id", ""), run.get("event", ""))
            started = item["startedAt"] or "9"  # not started yet: newer than any run that has
            result = item["conclusion"] if item["status"] == "COMPLETED" else "pending"
        result = RESULTS.get(result, str(result).lower())
        if key not in newest or started >= newest[key][0]:
            newest[key] = (started, result)
    checks: dict[str, str] = {}
    for key, (_, result) in sorted(newest.items()):
        same_name = sum(1 for other in checks if other == key[0] or other.startswith(f"{key[0]} ("))
        checks[f"{key[0]} ({same_name + 1})" if same_name else key[0]] = result
    return checks


def usual_checks(merged: list[dict[str, Any]], url: str) -> set[str]:
    """The checks, Cursor's aside, that most recently merged pull requests had, leaving out those whose newest commit had none."""
    ran = [set(read_checks(contexts_of(one["commits"]["nodes"][0]["commit"]))) for one in merged if one["url"] != url and one["commits"]["nodes"]]
    ran = [names for names in ran if names]
    if len(ran) < HISTORY_NEEDED:
        return set()
    return {name for name in set().union(*ran) if not name.startswith(CURSOR) and 2 * sum(name in names for names in ran) > len(ran)}


def changes_only_generated_docs(repo: str, commit: str) -> bool:
    files = [file["filename"] for file in parsed(gh("api", f"repos/{repo}/commits/{commit}?per_page={FILES_PER_PAGE}")).get("files", [])]
    return 0 < len(files) < FILES_PER_PAGE and all(file.startswith(GENERATED_DOCS) for file in files)


def bugbot_verdict(pull: dict[str, Any], commit: str, contexts: list[dict[str, Any]]) -> str:
    """`reviewed`, `pending`, `absent` (no Bugbot on this commit), or why it did not review."""
    runs = [item for item in contexts if item.get("name") == BUGBOT_CHECK]
    if any(run["status"] != "COMPLETED" for run in runs):
        return "pending"
    for review in pull["reviews"]["nodes"]:
        if BUGBOT_REVIEW in review["body"] and BUGBOT_STALE not in review["body"] and (review["commit"] or {}).get("oid") == commit:
            return "reviewed"
    if any(run["conclusion"] == "SUCCESS" for run in runs):
        return "reviewed"
    if not runs:
        return "absent"
    limited = any(BUGBOT_LIMIT in comment["body"] for comment in pull["comments"]["nodes"])
    return "did not review: Cursor usage limit" if limited else "did not review: no review on this commit"


def read_threads(pull: dict[str, Any]) -> list[dict[str, Any]]:
    threads = []
    for thread in pull["reviewThreads"]["nodes"]:
        comments = thread["comments"]["nodes"]
        if not thread["isResolved"] and comments:
            where = f"{thread['path']}:{thread['line']}" if thread["line"] else thread["path"]
            said = [{"author": login(comment), "text": plain(comment)} for comment in comments]
            threads.append({"id": comments[0]["databaseId"], "thread": thread["id"], "where": where, "outdated": thread["isOutdated"], "comments": said})
    return threads


def read_remarks(pull: dict[str, Any], judged: list[str]) -> list[dict[str, Any]]:
    """What was said outside threads. A bot's review of an older commit is left out; a person's still counts."""
    remarks = [{"author": login(item), "text": plain(item), "url": item["url"], "older_commit": False} for item in pull["comments"]["nodes"]]
    for item in pull["reviews"]["nodes"]:
        older = (item["commit"] or {}).get("oid") not in judged
        if not (older and is_bot(item)):
            remarks.append({"author": login(item), "text": plain(item), "url": item["url"], "older_commit": older})
    return [remark for remark in remarks if remark["text"]]


def read_board(owner: str, name: str, number: int) -> dict[str, Any]:
    """Where the pull request stands now."""
    repository = graphql(QUERY, owner=owner, name=name, number=number)["repository"]
    pull = repository["pullRequest"]
    commits = [node["commit"] for node in pull["commits"]["nodes"]]
    if not commits or commits[-1]["oid"] != pull["headRefOid"]:
        raise ReadError(f"GitHub has not caught up with the newest commit. Run again: lm-pr-review status {pull['url']}")
    judged = commits[-1:]
    if len(commits) > 1 and set(read_checks(contexts_of(commits[0]))) - set(read_checks(contexts_of(commits[1]))):
        if changes_only_generated_docs(f"{owner}/{name}", commits[1]["oid"]):
            judged = commits
    rollups = [commit["statusCheckRollup"]["contexts"] for commit in judged if commit["statusCheckRollup"]]
    if any(page["pageInfo"]["hasNextPage"] for page in [pull["reviewThreads"], *(one["comments"] for one in pull["reviewThreads"]["nodes"]), *rollups]):
        raise UserError(f"more than 100 checks, review threads or comments in one, which this tool does not read. Open: {pull['url']}")
    checks: dict[str, str] = {}
    for commit in judged:
        checks.update(read_checks(contexts_of(commit)))  # the newest commit's own result wins
    verdicts = [bugbot_verdict(pull, commit["oid"], contexts_of(commit)) for commit in reversed(judged)]
    if pull["state"] == "OPEN":
        for missing in sorted(usual_checks(repository["pullRequests"]["nodes"], pull["url"]) - set(checks)):
            checks[missing] = NOT_STARTED
    board = {
        "pull_request": pull["url"],
        "title": pull["title"],
        "state": "draft" if pull["isDraft"] and pull["state"] == "OPEN" else pull["state"].lower(),
        "commit": pull["headRefOid"],
        "judged_commits": [commit["oid"] for commit in judged],
        "unpushed": unpushed_commit(f"{owner}/{name}", pull["headRefName"], pull["headRefOid"]),
        "mergeable": pull["mergeable"].lower() if pull["state"] == "OPEN" else None,  # GitHub stops working it out after that
        "changes_requested_by": [login(review) for review in pull["latestOpinionatedReviews"]["nodes"] if review["state"] == "CHANGES_REQUESTED"],
        "checks": checks,
        "bugbot": next((one for one in ("pending", "reviewed") if one in verdicts), next((one for one in verdicts if one != "absent"), "absent")),
        "threads": read_threads(pull),
        "remarks": read_remarks(pull, [commit["oid"] for commit in judged]),
        "older_remarks_not_read": any(pull[kind]["pageInfo"]["hasPreviousPage"] for kind in ("comments", "reviews")),
    }
    blockers = find_blockers(board)
    board["blockers"] = [what for what, _ in blockers]
    board["clear"] = not blockers
    board["next"] = next_step(board, blockers)
    return board


def find_blockers(board: dict[str, Any]) -> list[tuple[str, str]]:
    """Everything in the way, most urgent first, each with the step that removes it."""
    url, checks = board["pull_request"], board["checks"]
    failed = [check for check, result in checks.items() if result not in (*FINE, *UNFINISHED)]
    unfinished = [check for check, result in checks.items() if result == "pending"]
    absent = [check for check, result in checks.items() if result == NOT_STARTED]
    by_hand = "if none comes, push again or run the repo's whole suite yourself"
    found = [
        (board["state"] == "closed", "closed without merging", "nothing, or reopen it"),
        (board["unpushed"], "a commit that is not pushed", "git pull --rebase, git push, then: lm-pr-review wait"),
        (board["mergeable"] == "conflicting", "conflicts with the base branch", "merge the base branch into this one and settle the conflicts"),
        (failed, f"failed: {', '.join(failed)}", f"read the failed check: gh pr checks {url}"),
        (
            board["threads"],
            f"open threads: {len(board['threads'])}",
            f"fix each thread or say why not: lm-pr-review answer {url} {board['threads'][0]['id'] if board['threads'] else ''} --body TEXT",
        ),
        (
            board["changes_requested_by"],
            f"changes requested by {', '.join(board['changes_requested_by'])}",
            "make the changes, then ask that reviewer to look again",
        ),
        (unfinished, f"not finished: {', '.join(unfinished)}", f"lm-pr-review wait {url}"),
        (absent, f"not started, though most merged pull requests had it: {', '.join(absent)}", f"lm-pr-review wait {url}; {by_hand}"),
        (not checks, "no check has run on this commit", f"lm-pr-review wait {url}; {by_hand}"),
        (board["mergeable"] == "unknown", "GitHub has not worked out yet whether it conflicts", f"lm-pr-review wait {url}"),
        (board["state"] == "draft", "a draft", f"when it is ready: gh pr ready {url}"),
    ]
    return [(what, step) for there, what, step in found if there]


def next_step(board: dict[str, Any], blockers: list[tuple[str, str]]) -> str:
    if board["state"] == "merged":
        return "nothing: the pull request is merged"
    if blockers:
        return blockers[0][1]
    if board["bugbot"] != "reviewed":
        return "review the change another way, since Bugbot did not; then read the remarks and merge by the repo's ## Merging rule"
    return "read the remarks, then merge by the repo's ## Merging rule"


def is_settled(board: dict[str, Any], before: dict[str, Any] | None, waited: float) -> bool:
    results = set(board["checks"].values())
    if "pending" in results or board["mergeable"] == "unknown":
        return False
    # GitHub starts no pull-request workflow on a conflict, and a failure needs a new push whatever comes later.
    known_bad = board["mergeable"] == "conflicting" or bool(results - {*FINE, *UNFINISHED})
    if NOT_STARTED in results and not known_bad and waited < LATE_SECONDS:
        return False
    same = before is not None and (before["commit"], before["checks"]) == (board["commit"], board["checks"])
    return same and waited >= SETTLE_SECONDS


def wait_for_board(owner: str, name: str, number: int, timeout_minutes: float) -> dict[str, Any]:
    began = time.monotonic()
    failed_reads = 0
    before: dict[str, Any] | None = None
    while True:
        waited = time.monotonic() - began
        try:
            board = read_board(owner, name, number)
            failed_reads = 0
        except ReadError:
            failed_reads += 1
            if failed_reads > FAILED_READS_ALLOWED:
                raise
        else:
            if board["state"] in ("merged", "closed") or is_settled(board, before, waited):
                return board
            before = board
            if waited >= timeout_minutes * 60:
                left = "; ".join(board["blockers"]) or "too short a wait to be sure that every check has started"
                raise UserError(f"still waiting after {timeout_minutes:g} min: {left}. Run: gh pr checks {board['pull_request']}")
        time.sleep(POLL_SECONDS)


def answer(owner: str, name: str, number: int, comment: int, body: str, keep_open: bool, dry_run: bool) -> dict[str, Any]:
    if not body.strip():
        raise UserError("--body is empty. Say what was fixed and in which commit, or why it is not a problem")
    board = read_board(owner, name, number)
    thread = next((item for item in board["threads"] if item["id"] == comment), None)
    if thread is None:
        raise UserError(f"no open thread {comment} on {board['pull_request']}. Run: lm-pr-review status {board['pull_request']}")
    result = {"thread": comment, "where": thread["where"], "replied": not dry_run, "resolved": not (keep_open or dry_run), "dry_run": dry_run}
    if not dry_run:
        try:
            result["reply"] = graphql(REPLY, thread=thread["thread"], body=body)["addPullRequestReviewThreadReply"]["comment"]["url"]
        except ReadError as problem:
            raise UserError(
                f"the reply may or may not be posted: {problem}. Look before answering again: lm-pr-review status {board['pull_request']}"
            ) from None
        if not keep_open:
            try:
                graphql(RESOLVE, thread=thread["thread"])
            except UserError as problem:
                raise UserError(
                    f"the reply is posted ({result['reply']}) but the thread is still open: {problem}. Do not answer again; resolve it there"
                ) from None
    left = [item["id"] for item in board["threads"] if item["id"] != comment]
    result["open_threads"] = left
    result["next"] = f"lm-pr-review answer {board['pull_request']} {left[0]} --body TEXT" if left else f"lm-pr-review wait {board['pull_request']}"
    return result


def print_board(board: dict[str, Any]) -> None:
    print(f"{board['title']}\n{board['pull_request']}  {board['state']}  commit {board['commit'][:8]}")
    if board["unpushed"]:
        print(f"not pushed: {board['unpushed'][:8]}, so nothing below is about it")
    if len(board["judged_commits"]) > 1:
        print(f"the newest commit changes only {GENERATED_DOCS}, so the checks and review of {board['judged_commits'][0][:8]} count too")
    print("checks: " + (", ".join(f"{check} {result}" for check, result in board["checks"].items()) or "none"))
    print(f"bugbot: {board['bugbot']}")
    print(f"open threads: {len(board['threads'])}")
    for thread in board["threads"]:
        print(f"\n[{thread['id']}] {thread['where']}{'  (the code has changed since)' if thread['outdated'] else ''}")
        for comment in thread["comments"]:
            print(f"  {comment['author']}: " + comment["text"].replace("\n", "\n    "))
    if board["remarks"]:
        print("\nremarks outside threads:")
        for remark in board["remarks"]:
            text = " ".join(remark["text"].split())
            cut = f"{text[:REMARK_CHARACTERS]}… (cut; all of it: {remark['url']})" if len(text) > REMARK_CHARACTERS else text
            print(f"  {remark['author']}{' (on an older commit)' if remark['older_commit'] else ''}: {cut}")
    if board["older_remarks_not_read"]:
        print(f"\nthere are older remarks, not read here: {board['pull_request']}")
    print(f"\nin the way: {'; '.join(board['blockers']) or 'nothing'}\nnext: {board['next']}")


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(prog="lm-pr-review", description="Wait for a pull request's checks and review, list what is open, answer it. Never merges.")
    verbs = parser.add_subparsers(dest="verb", required=True, parser_class=Parser)
    as_json = argparse.ArgumentParser(add_help=False)
    as_json.add_argument("--json", action="store_true", help="print the board as one JSON object")

    def verb(name: str, text: str, example: str) -> argparse.ArgumentParser:
        return verbs.add_parser(name, help=text, description=text, epilog=f"example: {example}", parents=[as_json])

    status = verb("status", "Checks, Bugbot's verdict and open threads, now.", "lm-pr-review status 594")
    wait = verb("wait", "The same, once every check on the newest commit has finished.", "lm-pr-review wait --timeout 20")
    for one in (status, wait):
        one.add_argument("pull_request", nargs="?", help="number, URL or branch (default: the current branch's)")
    wait.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_MINUTES, metavar="MINUTES", help="give up after this long (default: %(default)g)")
    reply = verb("answer", "Reply in a thread and resolve it.", 'lm-pr-review answer 594 4757848727 --body "Fixed in 7899a99: ..."')
    reply.add_argument("pull_request", help="number, URL or branch")
    reply.add_argument("comment", type=int, metavar="COMMENT_ID", help="the number `status` prints beside the thread")
    reply.add_argument("--body", required=True, help="the reply, in Markdown")
    reply.add_argument("--keep-open", action="store_true", help="reply without resolving the thread")
    reply.add_argument("--dry-run", action="store_true", help="say which thread it would answer; post nothing")
    return parser


def run(given: argparse.Namespace) -> int:
    owner, name, number = find_pull_request(given.pull_request)
    if given.verb == "answer":
        code = 0
        result = answer(owner, name, number, given.comment, given.body, given.keep_open, given.dry_run)
    else:
        result = wait_for_board(owner, name, number, given.timeout) if given.verb == "wait" else read_board(owner, name, number)
        if given.verb == "status" and result["mergeable"] == "unknown":
            time.sleep(CONFLICTS_SECONDS)  # the first read is what makes GitHub work it out
            result = read_board(owner, name, number)
        code = 0 if result["clear"] else 1
    try:
        if given.json:
            print(json.dumps(result))
        elif given.verb == "answer":
            done = "would reply" if given.dry_run else "replied and resolved" if result["resolved"] else "replied, left open"
            print(f"{done}: [{result['thread']}] {result['where']}\nopen threads left: {len(result['open_threads'])}\nnext: {result['next']}")
        else:
            print_board(result)
        sys.stdout.flush()
    except BrokenPipeError:
        # The reader (`head`) has what it wanted. The exit code still says how the pull request stands.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return code


def main(arguments: list[str] | None = None) -> int:
    try:
        return run(build_parser().parse_args(arguments))
    except UserError as problem:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
