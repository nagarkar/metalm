#!/usr/bin/env python3
"""lm-pr-review: wait for a pull request's checks and review, list what is still open, and answer it.

    lm-pr-review status [PR]              the checks, whether Bugbot reviewed the newest commit, the open threads
    lm-pr-review wait [PR]                the same, once every check has finished
    lm-pr-review answer PR ID --body ...  reply in a thread and resolve it

PR is a number, a URL or a branch; left out, it is the current branch's pull request. ID is the number `status` prints
beside a thread. The tool never merges, approves or closes anything: it reports, and the agent or owner decides.

Everything is about the pull request's newest commit, because a verdict on an older one says nothing about the fix:

- `wait` gives GitHub SETTLE_SECONDS after a push to show the new commit and to start its checks. Before that,
  "no check is pending" can mean that none has started.
- A finished Bugbot check is not a review. It also finishes, as neutral, when Cursor's usage limit stopped it. Bugbot
  counts as having reviewed when it left a review on the newest commit or its check succeeded there.
- A commit that is only in this checkout was never reviewed, so it counts as open.

Exit 0: nothing pending, failed or open. Exit 1 without `error:`: something is, and the board names it. Exit 1 with
`error:` on standard error: the tool could not find out. A review that Bugbot could not do does not change the exit
code, since waiting does not bring it; the board says so and the agent reviews the change another way.

Standard library and `gh` only, and it runs on Python 3.9, as lm_sync.py does.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from typing import Any

POLL_SECONDS = 20.0
SETTLE_SECONDS = 90.0
DEFAULT_TIMEOUT_MINUTES = 30.0
GH_TIMEOUT_SECONDS = 60
FAILED_READS_ALLOWED = 3  # in a row, while waiting: a dropped connection should not end a long wait
REMARK_CHARACTERS = 300

BUGBOT_CHECK = "Cursor Bugbot"
BUGBOT_REVIEW = "<!-- BUGBOT_REVIEW -->"
BUGBOT_STALE = "<!-- BUGBOT_REVIEW_STALE -->"
BUGBOT_LIMIT = "Bugbot couldn't run"
RESULTS = {"SUCCESS": "pass", "NEUTRAL": "skipped", "SKIPPED": "skipped"}  # any other finished result is a failure
FINE = ("pass", "skipped")
MARKUP = re.compile(r"</?(?:h[1-6]|p|br|a|b|i|summary|details|blockquote|picture|source|img)(?:\s[^>]*)?/?>")  # never `Vec<String>` in a finding
PULL_REQUEST_URL = re.compile(r"https://[^/]+/([^/]+)/([^/]+)/pull/(\d+)")

QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      url title state mergeable headRefOid headRefName
      reviewThreads(first: 100) {
        pageInfo { hasNextPage }
        nodes { id isResolved isOutdated path line comments(first: 50) { nodes { databaseId author { login } body } } }
      }
      comments(last: 30) { nodes { author { login } body } }
      reviews(last: 50) { nodes { author { login } body commit { oid } } }
      commits(last: 1) { nodes { commit { oid statusCheckRollup { contexts(first: 100) {
        pageInfo { hasNextPage }
        nodes {
          __typename
          ... on CheckRun { name status conclusion startedAt checkSuite { workflowRun { workflow { name } } } }
          ... on StatusContext { context state createdAt }
        }
      } } } } }
    }
  }
}
"""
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


def graphql(query: str, **variables: Any) -> dict[str, Any]:
    fields: list[str] = []
    for key, value in variables.items():
        # -F turns a value into a number and reads a file for "@name"; text a person wrote must go through -f.
        fields += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
    data: dict[str, Any] = json.loads(gh("api", "graphql", "-f", f"query={query}", *fields))["data"]
    return data


def find_pull_request(given: str | None) -> tuple[str, str, int]:
    """Owner, repo and number of the pull request `given` names, or of the current branch's."""
    match = PULL_REQUEST_URL.match(given or "")
    if match is None:
        url = json.loads(gh("pr", "view", *([given] if given else []), "--json", "url"))["url"]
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
    if here == newest or not git("rev-list", "--max-count=1", f"{newest}..{here}"):
        # Nothing here that GitHub lacks; or GitHub's commit is unknown here, and then this checkout is the older one.
        return None
    return here


def plain(body: str) -> str:
    """A comment's words, without the hidden markers, folded sections and buttons that bots add."""
    for pattern in (r"<!-- LOCATIONS START.*?LOCATIONS END -->", r"<!--.*?-->", r"<details>.*?</details>", r"<div>.*?</div>", r"<su[bp]>.*?</su[bp]>"):
        body = re.sub(pattern, "", body, flags=re.DOTALL)
    return re.sub(r"\n\s*\n+", "\n", MARKUP.sub("", body)).strip()


def login(item: dict[str, Any]) -> str:
    return str((item["author"] or {}).get("login", "ghost"))


def read_checks(contexts: list[dict[str, Any]]) -> dict[str, str]:
    """The newest run of each check: `pending`, `pass`, `skipped`, or GitHub's word for what went wrong."""
    newest: dict[str, tuple[str, str]] = {}
    for item in contexts:
        if item["__typename"] == "StatusContext":
            name, started, state = item["context"], item["createdAt"] or "", item["state"]
            result = "pending" if state in ("PENDING", "EXPECTED") else state
        else:
            workflow = ((item["checkSuite"] or {}).get("workflowRun") or {}).get("workflow") or {}
            name = f"{workflow['name']} / {item['name']}" if workflow else item["name"]
            started = item["startedAt"] or "9"  # not started yet: newer than any run that has
            result = item["conclusion"] if item["status"] == "COMPLETED" else "pending"
        result = RESULTS.get(result, str(result).lower())
        if name not in newest or started >= newest[name][0]:
            newest[name] = (started, result)
    return {name: result for name, (_, result) in sorted(newest.items())}


def bugbot_verdict(pull: dict[str, Any], contexts: list[dict[str, Any]]) -> str:
    """`reviewed`, `pending`, `absent` (no Bugbot on this commit), or why it did not review."""
    runs = [item for item in contexts if item.get("name") == BUGBOT_CHECK]
    if any(run["status"] != "COMPLETED" for run in runs):
        return "pending"
    for review in pull["reviews"]["nodes"]:
        if BUGBOT_REVIEW in review["body"] and BUGBOT_STALE not in review["body"] and (review["commit"] or {}).get("oid") == pull["headRefOid"]:
            return "reviewed"
    if any(run["conclusion"] == "SUCCESS" for run in runs):
        return "reviewed"
    if not runs:
        return "absent"
    limited = any(BUGBOT_LIMIT in comment["body"] for comment in pull["comments"]["nodes"])
    return "did not review: Cursor usage limit" if limited else "did not review: no review on this commit"


def read_board(owner: str, name: str, number: int) -> dict[str, Any]:
    """Where the pull request stands now."""
    pull = graphql(QUERY, owner=owner, name=name, number=number)["repository"]["pullRequest"]
    rollup = pull["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    contexts = rollup["contexts"] if rollup else {"nodes": [], "pageInfo": {"hasNextPage": False}}
    if contexts["pageInfo"]["hasNextPage"] or pull["reviewThreads"]["pageInfo"]["hasNextPage"]:
        raise UserError(f"more than 100 checks or review threads, which this tool does not read. Open: {pull['url']}")
    threads = []
    for thread in pull["reviewThreads"]["nodes"]:
        comments = thread["comments"]["nodes"]
        if not thread["isResolved"] and comments:
            where = f"{thread['path']}:{thread['line']}" if thread["line"] else thread["path"]
            said = [{"author": login(comment), "text": plain(comment["body"])} for comment in comments]
            threads.append({"id": comments[0]["databaseId"], "thread": thread["id"], "where": where, "outdated": thread["isOutdated"], "comments": said})
    said_on_newest = [review for review in pull["reviews"]["nodes"] if (review["commit"] or {}).get("oid") == pull["headRefOid"]]
    remarks = [{"author": login(item), "text": plain(item["body"])[:REMARK_CHARACTERS]} for item in pull["comments"]["nodes"] + said_on_newest]
    checks = read_checks(contexts["nodes"])
    board = {
        "pull_request": pull["url"],
        "title": pull["title"],
        "state": pull["state"].lower(),
        "commit": pull["headRefOid"],
        "unpushed": unpushed_commit(f"{owner}/{name}", pull["headRefName"], pull["headRefOid"]),
        "conflicts": pull["mergeable"] == "CONFLICTING",
        "checks": checks,
        "bugbot": bugbot_verdict(pull, contexts["nodes"]),
        "threads": threads,
        "remarks": [remark for remark in remarks if remark["text"]],
    }
    board["clear"] = not (board["unpushed"] or board["conflicts"] or threads or any(result not in FINE for result in checks.values()))
    board["next"] = next_step(board, number)
    return board


def next_step(board: dict[str, Any], number: int) -> str:
    if board["state"] != "open":
        return f"nothing: the pull request is {board['state']}"
    if board["unpushed"]:
        return "git push, then: lm-pr-review wait"
    if board["conflicts"]:
        return "merge the base branch into this one and settle the conflicts"
    if any(result not in (*FINE, "pending") for result in board["checks"].values()):
        return f"read the failed check: gh pr checks {number}"
    if board["threads"]:
        return f"fix each thread or say why not: lm-pr-review answer {board['pull_request']} {board['threads'][0]['id']} --body TEXT"
    if "pending" in board["checks"].values():
        return f"lm-pr-review wait {board['pull_request']}"
    if board["bugbot"].startswith("did not review"):
        return "review the change another way; Bugbot did not"
    return "read the remarks, then merge by the repo's ## Merging rule"


def is_settled(board: dict[str, Any], waited: float) -> bool:
    if "pending" in board["checks"].values():
        return False
    started = bool(board["checks"]) and board["bugbot"] != "absent" and not board["unpushed"]
    return started or waited >= SETTLE_SECONDS


def wait_for_board(owner: str, name: str, number: int, timeout_minutes: float) -> dict[str, Any]:
    began = time.monotonic()
    failed_reads = 0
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
            if board["state"] != "open" or is_settled(board, waited):
                return board
            if waited >= timeout_minutes * 60:
                pending = [check for check, result in board["checks"].items() if result == "pending"]
                raise UserError(f"still pending after {timeout_minutes:g} min: {', '.join(pending) or 'the first check'}. Run: gh pr checks {number}")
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
        result["reply"] = graphql(REPLY, thread=thread["thread"], body=body)["addPullRequestReviewThreadReply"]["comment"]["url"]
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
    if board["conflicts"]:
        print("conflicts with the base branch")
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
            print(f"  {remark['author']}: " + " ".join(remark["text"].split()))
    print(f"\nnext: {board['next']}")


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


def main(arguments: list[str] | None = None) -> int:
    try:
        given = build_parser().parse_args(arguments)
        owner, name, number = find_pull_request(given.pull_request)
        if given.verb == "answer":
            result = answer(owner, name, number, given.comment, given.body, given.keep_open, given.dry_run)
            if given.json:
                print(json.dumps(result))
            else:
                done = "would reply" if given.dry_run else "replied and resolved" if result["resolved"] else "replied, left open"
                print(f"{done}: [{result['thread']}] {result['where']}\nopen threads left: {len(result['open_threads'])}\nnext: {result['next']}")
            return 0
        board = wait_for_board(owner, name, number, given.timeout) if given.verb == "wait" else read_board(owner, name, number)
        if given.json:
            print(json.dumps(board))
        else:
            print_board(board)
        return 0 if board["clear"] else 1
    except UserError as problem:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
