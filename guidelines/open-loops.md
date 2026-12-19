# Open loops
Scope: anything the owner started and left halfway, or that waits on the owner, in any *lm repo or Claude session; and how it reaches the owner's phone. Mac banners for job failures and long verbs: scheduling.md.

Not built yet: the store, `superlm-loops` and the Slack bot are metalm issues #184 (store and CLI), #185 (Slack bot), #186 (8:00 digest). Until `command -v superlm-loops` finds it, a session skips the start check below and names its unfinished steps in its wrap-up recap, writing nothing.

## What an open loop is
- One item waiting on the owner. Two kinds:
  - `session`: a Claude session's step left undone when it wrapped up.
  - `waiting`: something an app or job found that waits on the owner (podlm: a guest replied, a draft is ready to send, a brief is ready to review, no reply after 7 days).
- GitHub issues are not open loops. They stay in GitHub; `ready-for-human` keeps its meaning (index.md).
- `repo` is the GitHub repository's name (`podlm` for nagarkar/podlm), never a folder or worktree name.
- An item: repo, key, kind, title, what to do, link (opens the thing: a Studio page, a PR, a session id), session id when a session wrote it, opened, updated, closed, closed by (writer or owner), reason (`done`, `drop`, `cleared`).

## The store
- One SQLite file on the mini, `~/.local/state/superlm/loops.db`, owned by `superlm-loops` (metalm `bin/`, linked into `~/.local/bin` by `install.sh`). launchd jobs call it by full path, `$HOME/.local/bin/superlm-loops` (their PATH lacks `~/.local/bin`).
- On the iMac the same command runs itself on the mini over ssh. The host alias is a per-Mac setting outside git (operations.md#two-macs). When the mini cannot be reached, the item goes to a local outbox (`~/.local/state/superlm/loops-outbox.jsonl`) and is sent by the next call; `superlm-loops doctor` reports a non-empty outbox.

## Adding and closing
- CLI only; no repo imports metalm code.
  - `superlm-loops add --repo R --key K --kind session|waiting --title T [--do D] [--link URL] [--session ID] [--ping]`
  - `superlm-loops close --repo R --key K [--reason done|drop|cleared]`
  - `superlm-loops list [--repo R] [--all] [--json]`, `superlm-loops doctor`
- The writer chooses the key, and the key names the event, not a state (`prospect-42-reply-<message id>`, not `prospect-42-waiting`). Adding an open key updates it silently (`--ping` pings only when the item is first added); adding a closed key changes nothing, so an item the owner closed never reopens. A new event gets a new key.
- The writer closes its item when the condition clears (podlm closes "draft ready" when the draft is sent). The owner closes any item from Slack (Done / Drop) or the CLI.
- Never fail the caller: a write that cannot be made is logged, queued in the outbox, and the verb or job goes on.
- A publisher with its own in-app feed (podlm Studio's bell, `studio/notify.py`) posts there too. Which items go to its feed, to the open-loops list, or both is the publisher's own setting, default both.

## Sessions
- At wrap-up, a session with steps not done runs `superlm-loops add --kind session` once per step: key `<session id>-<step number>`, title the step, link the session id, repo the session's repo. No `--ping`. A step that continues an item listed at start keeps that item's key, so it updates instead of duplicating.
- At session start, run `superlm-loops list --repo <repo>` and name the open items for this repo in one line. A session that does one of those steps closes it with `--reason done`.

## Reaching the owner
- **Slack**, through a bot on the mini (a launch agent, Socket Mode, so no public URL and no Tailscale change). It posts to one channel of the owner's.
- `--ping` items (`waiting` kind, as a rule) post at once: one message each, with the link and Done / Drop buttons. A tap closes the item on the mini.
- `session` items do not ping. They appear in one pinned message, kept up to date in place with every open item, and in the digest. Every item in both carries Done / Drop.
- **Digest**, daily at 8:00, a launchd job on the mini (scheduling.md checklist): what is still open, oldest first. An item open 14 days also gets Keep; Keep restarts its 14 days.
- Nights: Slack's own Do Not Disturb. Item titles are stored at Slack; nothing secret goes in a title.
- `superlm-notify` stays the Mac banner for job failures and long verbs; it is not an open loop.

## Decisions
The owner's words, from the design session of 2026-12-19 (choices in that session's questions), unless dated otherwise.
- The problem, 2026-12-18: "I start a Claude session somewhere, I say we need to do A, B, C, D, E, we stop at B and we haven't done C, D, and E. And then I never follow up on that because I forget about it. And you don't really let me know either. But that's something that we need kind of a standard way for you to inform me of, for me having to go and deal with things that I've started and left halfway or that need my attention."
- First user, 2026-12-18: "get its own session in MetaLM, but we need to integrate it with this work" (podlm's guest reminders, nagarkar/podlm#302).
- What counts: decided, chose "Without the issues" (session leftovers and waiting-on-you items; GitHub issues stay in GitHub).
- Where it lives: decided, chose "On the mini".
- Adding and closing: decided, chose "As proposed" (CLI with writer-chosen keys; writers close their own items; the owner can close any; the session rule).
- Phone: the owner asked "Can we integrate with google chat, or slack or soemthing like that?", then decided, chose "Slack". Google Chat was set aside because its incoming webhooks need a paid Google Workspace account.
- How often: decided, chose "As proposed" (waiting items ping at once; session leftovers wait for the 8:00 digest; "keep or drop?" at 14 days).
- Code home: decided, chose "Inside metalm" (over a new repo).
- Bell and Slack: "in general, I think we should do the notifications both on the bell and the slack. not one or the other. Maybe keep it configurable froom the publisher side, based on where they want to notify."
