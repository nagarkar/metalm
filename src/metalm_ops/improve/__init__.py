"""Activity-driven small improvements, proposed by Codex and independently reviewed by Claude.

Python owns the worktrees, gates, publishing, decisions and run ledger; agents
only edit a proposal or judge a diff. Configuration opts repositories in.

Decisions:
- A dry run calls no agent and writes nothing; `--no-pr` rehearses the proposal and gates without publishing. (owner)
- Codex proposes; a Claude verifier must confirm the quoted claim, then two independent Claude calls review; both must approve clearly with confidence at least 0.8, and checks must pass, before Python merges. (owner)
- A live checkout is updated right after a merge, and again by the nightly job for what that missed, only when it is on main and the update touches none of its uncommitted files; git decides, and a checkout on another branch is reported, never switched.
- Configured daytime slots never wake the Mac; changed-line demand supplements a weekly floor for every applicable lens. (owner)
- Three judge-rejected PRs or five qualifying runs without a PR publish a visible brake in metalm; only the owner can resume it through an unbrake PR. (owner)
- Bug hunts spend the weekly Codex quota up to `[improve] quota_target_percent`, spread over the week; a bug counts only when its test fails on the original code and passes with the fix. (owner)

Terms:
- **bug hunt**: one Codex reading of a repository, from a file Python picked, that must return a fix and a test proving the bug.
- **quota pace**: the share of the weekly Codex quota that may be used by now, the owner's own use included.
- **improve run**: one serial pass over the opted-in repositories, with a durable row per repository.
- **call ledger**: the provider, prompt hashes, duration, outcome and reported cost of every attempted agent call.
"""
