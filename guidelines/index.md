# metalm index
Rules ending `(owner)`, and every rule in a section or file that opens with `(owner)`, are the owner's; the rest are agent-drafted and may change.
Scope: every repo whose `CLAUDE.md` imports this file. These rules beat skill defaults. A repo's documented exception (an `(owner)` rule in its code or `docs/design/`) beats these.

## Read before acting

| When you are about to… | Read `~/.claude/metalm/guidelines/` |
|---|---|
| name anything: a variable, file, verb, flag, board key, term or test | `coding.md#names` |
| write a CUJ or its test, file a work item, or record an owner decision | `requirements.md` |
| record a design decision, write a package docstring, generated docs, or a diagram | `design.md` |
| design or review structure: principles, patterns, concurrency, database choice and schema; write or change a state machine, active object, event or command | `architecture.md`; state machines: `state-machines.md` |
| write SQL, a migration, or query a database | `coding.md#storage-and-migrations` |
| plan a non-additive migration or a refactor spanning several PRs or repos | `coding.md#major-migrations-and-multi-step-refactors` |
| share a database between repos, or point a repo at another repo's database | `coding.md#sharing-one-database-between-repos` |
| put `.env` outside the checkout, share one between repos, or read a new environment variable | `coding.md#where-env-lives` |
| write or change a CLI verb, its help, completion, board, `setup` or `doctor` | `cli.md` |
| write code, skill, MCP server, or an LLM call | `coding.md` |
| write or change tests, or claim something works; change touch, gestures or a phone layout, or claim it works on a phone | `testing.md`; phone: `testing.md#phone-testing` |
| move code between repos, or decide where a test belongs | `testing.md#where-tests-live` |
| touch a served page, server, launch agent, Tailscale; work on more than one Mac | `operations.md`; Macs: `operations.md#two-macs` |
| check, diagnose or screenshot a served page (including "the owner cannot see it") | `operations.md#browser-checks` and `operations.md#served-apps` |
| design or change a page's layout or navigation, hand over a UI feature, give an app its icon or favicon, or make a page or artifact with text for the owner to approve | `ui.md` |
| create or change a scheduled job (launchd, local scheduled task, cloud routine) or unattended work; remind the owner of something waiting on them | scheduled job: `scheduling.md`, the checklist for its type; reminder: `open-loops.md` |
| write an install script | `install-scripts.md` |

## Repo layout

- `CLAUDE.md` is the one loaded file; `AGENTS.md` is a symlink to it. It follows the `metalm-setup` template and nothing else: the import line, what the repo is, its commands, its exceptions to metalm (each pointing to its `(owner)` rule), and agent-skill pointers. It never restates a metalm rule; repo knowledge lives in the code, the skill or the generated docs. (owner)
- The code is the design and the requirements (owner): area docs are package docstrings; decisions that span modules are inline rules marked `(owner)`, one answer per question, no dates or history (git keeps it); CUJs are markers on e2e tests. All of it is generated into `docs/generated/` (committed; never hand-edited). `docs/design/` only for decisions no code owns. Details: `design.md`, `requirements.md`.
- Work items are GitHub issues (`gh`). Issues are transient deltas; the code is the truth.
- Never create `CONTEXT.md`, `docs/adr/`, `docs/requirements/`, `.scratch/`, `backlog.md`, or a numbered decision log.
- Skills that say `CONTEXT.md` mean `docs/generated/glossary.md` (write terms in the owning package docstring). Skills that say ADR mean an `(owner)` rule in the owning package docstring. "Publish to the issue tracker" = create a GitHub issue; "fetch the ticket" = `gh issue view <n> --comments`.
- "Set up a repo" / "make the repo compliant with guidelines" → `metalm-setup` skill.

## Session

- Start: read `docs/generated/index.md` and the area's package docstring, and run the repo's `doctor`/status verb, then the auto-improve check (`auto-improve.md#session-start-check`) and the repo's open loops (`open-loops.md#sessions`); do not redo design or scaffolding. One session per working directory.
- Token order: fewest turns > fewest output tokens > least uncached input > cached input. Terse replies; `Edit`, not full rewrites; never echo files; subagents for wide searches.
- End: steps not done become open loops (`open-loops.md#sessions`); run `/harvest-tools`; also whenever the same ad-hoc script runs a second time.

## Git and work items

- Branch for every change; never commit to `main` (the pre-commit hook `no-commit-to-branch` enforces it). Commit to a branch only on the Mac that made it (`operations.md#two-macs`). Push `main` or force-push only on the owner's word in chat. The repo's skill states its merge rule (`## Merging`, written by `metalm-setup`; it names its exceptions and the point at which the owner must revisit it: a second contributor, user or shared service); record one-off authorizations with date and issue number. Before merging a PR, read every review comment on it (bots included). Address each valid one with a commit; reply to each one that is not, saying why. The pre-commit hooks and the whole suite pass. Merging is the default once those hold, unless the repo's `## Merging` says otherwise. The exception: a scenario the automated tests do not cover needs a human check. Then ask the owner to test one concrete case that is pertinent to their present work, with the link and the steps, and merge after they report. If no such case exists, add an automated test that covers it, or ask the owner for advice. (owner)
- One PR per change. Automation (CI, bots) opens PRs; it never merges, approves, or closes them, except a commit or PR that changes only `docs/generated/`, which agents may merge, and a PR labelled `auto-improve`, which the auto-improve system merges or closes by its own review (`auto-improve.md`). (owner)
- Commit after each completed step. Subject: one sentence of behavior change + `(#<issue>)`; `Closes #N` where it finishes.
- `git status` before assuming a change landed. Never commit over the owner's uncommitted work.
- Defects: filed as an issue before the fix, only on the owner's confirmation. The issue carries a repro example, the expected and the actual outcome, evidence file:line, the owner's verdict verbatim, and the commit + data version. Mention a filed defect once; keep the defect queue out of domain briefings. Feature requests may be filed too; they carry the expected outcome of the actions taken. An issue holds only what is in the repo or in the public domain. Information from the owner's private directories (anything outside the repo) does not go in. When an issue needs it, ask the owner to choose one: a standing exception in the repo's skill, as an override to this rule; or a local store they set up (a file, or a database if one is available) holding the private data keyed by an identifier. The issue then cites the identifier. (owner)
- `gh`: bodies via heredoc; `gh issue view N --comments`; `gh issue list --json … --jq`; `--add-label`/`--remove-label`; close with `--comment`. Issues and PRs share numbers: resolve `#N` with `gh pr view`, fall back to `gh issue view`. PRs are not a request or triage surface.
- Triage labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. `ready-for-agent` = doable without the owner; `ready-for-human` = ask, do not guess. An open question for the owner becomes a `ready-for-human` issue. Work issues in milestone order.

## Asking and approvals

- Ask one question at a time, with your recommendation. Ask only for blocking or product-judgment calls.
- A multi-step instruction is one instruction: carry it end to end. Offer follow-ups; do not run them unasked.
- Never approve a gate, answer a review item, tag a release, or send anything to a vendor on the owner's behalf. Never present an automated pick as the owner's. (owner)
- Run a billed verb's `--dry-run` first. Ask before a spend above $0.50 (billed verbs in one request count together), stating the cost; at or below, run it and report the cost. (owner) Nothing public without approval in chat. Show dry-run output before `--live`. Never run an irreversible "accept all" (e.g. `resolve --all`) unless asked, and then only for what was named.
- When a rule blocks you, say so; do not work around it. Flag contradictions with an `(owner)` rule; never override silently.
- Leave system settings to the owner.

## Owner data

- Never mutate owner data or owner-authored content silently. Propose wording; apply only when told. Mechanical operations are fine.
- Check every place state lives before assuming where it is.
- Destructive SQL (`DROP`, `TRUNCATE`, `DROP COLUMN`, `DELETE`/`UPDATE` without a targeted `WHERE`): print it and wait for the owner's confirmation. Query with read-only access. More: `coding.md#database-safety`.

## Writing for the owner

- Every setting, flag, pin or config value named comes with its location: file path (line for code), or "proposed, does not exist yet" + the file it would live in; also its default, and whether the file is global or per-unit. (owner)
- Terse. Lead with the action; report outcomes, not effort. Plain words, not pipeline jargon. No pasted JSON or old/new text in chat. Summaries 3–5 bullets; no long walkthroughs unless asked. Report in prose per unit (staged, written, left out, skipped). After tool output, state the next action it implies; do not stop at status.
- Mark owner decisions `(owner)` where they are written down; no date.
- A PR or issue body opens with why it exists, in plain words: what was wrong for the owner, what changes, and what they will notice or check. Review ids, file lists and test counts come after, or not at all. Why: the owner read a PR and a tracking issue built from review finding ids and asked "Why does this exist? Why is it required?" (podlm, 2026-12-09).
- **Links:** whenever you ask the owner to open, try, fill in, check or review anything in a web app, Doc, page or PR (a review, a setup step, "try it", "look at this"), put the full link in that same message, to the exact page and not only the app's root, and say what to do there. Check it is live first (`operations.md#handing-out-links`). Never write "the page", "the app" or "Settings" without its link. A phone review page is phone-ready. (owner)
- Surface warnings, conflicts and open questions unprompted.

## Memory

- Memory notes carry **Why:**, **How to apply:**, `[[links]]`; `MEMORY.md` is a one-line index.
- Decisions and rules belong in the code (package docstrings) or metalm, not memory; move them and delete the note. Correct or delete superseded notes.
- Before recording a lesson, check it is not already done (`git log`, code).
