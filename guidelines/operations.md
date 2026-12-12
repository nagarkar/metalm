# Operations
Scope: served apps on this Mac, their servers and launch agents, and checking pages in a browser. Scheduled and unattended work: scheduling.md.

## Served apps
(owner) Every rule in this section is the owner's.
- Every app serves its page on loopback behind `tailscale serve`, all apps under one tailnet name, one HTTPS port each.
- The tailnet name and the port table (app, tailnet HTTPS port, local server, launch agent) live in the owner's global `~/.claude/CLAUDE.md` under `## Served apps (this Mac)`, never in git. It is the one place ports are recorded. (owner)
- User-specific details (host names, tailnet names, this Mac's ports, account ids, personal paths, and any other names or tables that identify the owner or this machine) never enter git, nor the text of PRs and issues: not in guidelines, skills, docs, tests, fixtures, commit messages or PR bodies. They live in exactly one of: (owner)
  - the owner's global `~/.claude/CLAUDE.md`, one section per kind (`## Served apps (this Mac)`), for what every session may need;
  - Claude's memory for the repo (`~/.claude/projects/<repo>/memory/`), for what only that repo's sessions need;
  - the repo's gitignored `.env`, for values code reads at run time (keys, pointers).
  Tests use placeholders such as `host.example.ts.net`; skills and docs point to the section by name ("the tailnet name in `~/.claude/CLAUDE.md`").
- One port per app. Never map paths under one port: Tailscale forwards the prefix and pages use root-relative routes. Never use `--set-path`. Never take another app's port.
- The app binds loopback only; `tailscale serve` fronts it. Answer only Host headers naming this machine (loopback, `*.ts.net`), else 421.
- The page the owner looks at is the app's one real server. A running server keeps the code it started with, so a change does not exist for the owner until that server is restarted onto it.
- One local server process per app hosts all its pages (job UI, dashboard, approvals); no cloud hosting until missed runs prove a need. One server per unit of work where the app has units (e.g. gamelm: one SKU per server, named on the command line).
- `doctor` checks Tailscale is connected and prints the URL. It should warm the cert: the first HTTPS hit takes ~12 s.
- `doctor` checks the real server is not older than its code: it compares the server process's start time with the newest commit touching served code and fails with "server is older than HEAD: `launchctl kickstart -k gui/$(id -u)/com.<owner>.<app>.serve`". A merge that skipped the restart is caught by the next `doctor` run instead of by the owner. (owner)
- A new app takes the next free tailnet port and gets a row in the owner's table (`~/.claude/CLAUDE.md`), a launch agent, and a sandbox script before its first UI change.

## tailscale serve
- `tailscale serve` changes exposure. You may run it yourself to serve again a port that has been served before: the app's tailnet port in the served-apps table, pointed at that app's own local server. Everything else related to Tailscale (a new port, another app's port, `off`, `reset`, Funnel, settings): run it only on the owner's word in chat.
- One form only: `tailscale serve --bg --https=<port> http://127.0.0.1:<local>`. Always pass `--https` explicitly; a bare `--bg <port>` takes the 443 slot. Superseded forms: `--https=8443 8777` (no URL), bare `serve --bg <port>`.
- Confirm with `tailscale serve status`.
- Run Tailscale commands unsandboxed or ask the owner to run them in a terminal (the sandbox fails with "The Tailscale GUI failed to start"). CLI path: `/usr/local/bin/tailscale`.

## Launch agents
- The real server runs under a launch agent: starts at login, restarts if it dies, logs to `~/.<app>/logs/serve.log`.
- The plist template lives in the repo under `scripts/` (`scripts/com.<owner>.<app>.serve.plist`); the installed copy in `~/Library/LaunchAgents/` is machine-specific and not committed.
- The owner installs launch agents. Claude Code will not add anything that starts at login; print the install command instead.
- Restart only with `launchctl kickstart -k gui/$(id -u)/com.<owner>.<app>.serve`, allowed for that one command in the repo's `.claude/settings.local.json`.
- launchd wins over `nohup`. Never start a server detached with `nohup`, not even as a fallback when `/health` fails.
- An app without a launch agent yet: ask the owner to install one before relying on restarts. Until then ask the owner to restart the server; do not start or stop it yourself.

## After every change that touches an app's pages
1. Run the tests.
2. Restart the real server through its launch agent (`launchctl kickstart -k …`). Never stop the server's process by hand.
3. Check the change on the real server, read-only, in the browser, in every state the page draws differently (with and without a chosen item, default and custom settings). Look only: no clicks that write.
4. For states the real data lacks, use the repo's sandbox script.
5. Report what was checked, in which states, and anything that could not be checked.
- Report a change as visible after the real server has been restarted with the change and checked.
- Restart and check are part of "done". If the restart is not possible (no launch agent, permission missing), say so plainly and ask the owner to restart.

## Sandbox script
- Every served app has one: `scripts/sandbox_server.sh [port]`.
- It starts a throwaway server on a spare port and declines the real port.
- Each start makes a fresh copy of the app's data outside the real data directory (declines a path inside it). Copy SQLite with `sqlite3 … ".backup"` so it is consistent while the real server runs.
- It strips credentials that act outside the Mac (brokers, email, payments) from the environment, so nothing tapped in the sandbox reaches anywhere.
- Change anything there; stop it when done. Its state is lost on next start.

## Boundaries
- For simple apps, avoid large frameworks that require upgrades like FastAPI, Flask, Streamlit (for python)  React or a Node build. Use tailscale and avoid auth inside the app (login pages, sessions, or tokens in the app code), 
- Avoid public tunnels for security reasons. Avoid relying on mac firewall rules for securing traffic.
- Stop the real server only by asking the owner to unload its agent (`launchctl bootout gui/$(id -u)/com.<owner>.<app>.serve`). A process killed by hand is restarted by launchd on the old code or leaves the port held.
- No second server against an app's real data, ever. Two code versions on one database overwrite each other's caches, and the owner's server keeps showing the old code.
- Keep an old surface (and its scheduled sync) running until the new one has carried a real session.

## Handing out links
- Before handing out an app link, verify it is live: `curl` its `/health`, and `tailscale serve status`. Then reply with just the link.
- Phone review pages have a measured size budget; over it, split into linked parts. Never trim content or guess a bigger budget.
- Self-contained HTML review pages need no local server; publish with the same file path so the URL stays stable on republish.

## Browser checks
- Check pages in real Chrome, driven with `mcp__claude-in-chrome__*`, at desktop width and at 375 px mobile width. Width checks layout; touch and gestures are checked on a simulated phone (`testing.md#phone-testing`).
- This holds for diagnosis too. When the owner reports a page as missing or broken, check it in real Chrome or with `curl` against the tailnet URL, never the Browser pane: its blocked fetches look like a broken page and send the diagnosis the wrong way.
- Exception: the pane blocks fetches only on the tailnet name; on `http://127.0.0.1:<port>` they work. Its `mobile` preset is then the one true 375 px check: real Chrome will not size a window below ~500 px, and headless Chrome renders at 500 px whatever `--window-size` says. Use it on loopback for layout only, read-only, and say so. (owner)
- Beyond "it renders", the check answers the readability questions in `ui.md`.
- The Claude desktop Browser pane (`mcp__Claude_Browser__*`) cannot run local fetch-based apps: every fetch and API POST fails `net::ERR_BLOCKED_BY_CLIENT`. Never use it to check a served app. It also suppresses native `confirm()`, so pages use inline confirms.
- The in-app preview renders local files statically; Chrome tools cannot click inside an Artifact frame. Verify Artifact page logic with a headless jsdom harness (optional dev check behind a node/jsdom presence test).

## Sandboxed shell quirks
- Install skills with `npx skills add … --copy`.
- Browser-opening logins (OAuth) run via Bash, never MCP, and only on the owner's request in chat; say a browser will open first; long timeout (≥5 min). Only the `login` verb opens a browser; every other verb stops with "run <login>" when auth lapses.
- Run heavy installs sequentially (parallel installs exhausted vnodes).

## Two Macs
The owner works on the same repos from more than one Mac. GitHub carries the code between them; `lm-sync` carries what git must not; `lm-remote-test` sends a commit straight to the other Mac, for one test run.
- Each Mac has its own clone of every repo. Never put a checkout in a synced folder (iCloud, Dropbox) or on a network share: both corrupt git and SQLite.
- Before starting work on a Mac, run `lm-sync`: the one command that levels it. Never add a second sync command; extend this one (owner). `--dry-run` writes nothing.
  - Repos: clones missing `*lm` repos, fast-forwards clean checkouts on the default branch, and lists work that is only on either Mac.
  - The other Mac, both ways: API keys and sign-ins, gitignored config, and Claude's notes labelled `scope: shared`. Ports, page addresses, and folder, database and command paths stay per Mac (the exact list: `tools/lm_sync_other_mac.py`).
  - What changed on one Mac since the last run is carried to the other, with a copy of the old file in `~/.local/state/metalm/sync-backups`. What changed on both is left alone and named. Show the owner both; they choose, with `--take here|there ID`.
  - The other Mac's address lives in `~/.ssh/config` under the host name `lm-other-mac`, on each Mac, never in git. When it is asleep, `--repos-only` does the rest.
- It updates files, not running processes: restart a served app whose code moved (`#launch-agents`), and reinstall a venv it names.
- To run a full suite on the other Mac, run `lm-remote-test <repo> [branch]` on the Mac you work on. It sends the commit over SSH, not through GitHub, so unpushed commits work; it tests in a temporary worktree and removes it. `--include-uncommitted` sends working files too. Never edit, commit or open live data on the worker for this.
- A repo whose install is more than `pip install -e ".[dev]"`, or whose tests are not `.venv/bin/pytest`, declares both in a committed `lm-remote-test.ini` (keys: `tools/lm_remote_test.py`). Update it in the PR that changes the install. A repo whose suite needs what only the worker's own checkout holds (a prebuilt firmware folder, a `.env`, a folder outside git) is tested there instead: send the branch as a git bundle built from that checkout's `HEAD` (the worker's checkouts cannot fetch from GitHub, and a fetch that fails silently tests the wrong commit), add a worktree from it, link the checkout's `.venv` and copy what the suite needs, then remove the worktree.
- The worker's address, user and key live in `~/.ssh/config` under the host name `lm-worker`, never in git. The owner sets up SSH, its keys and the power settings on both Macs.
- A branch belongs to the Mac that made it; only that Mac commits to it. Name it `<mac>/<topic>`, with a short name per Mac. A branch the harness named (`claude/…`) belongs to the Mac its session ran on.
- To carry on from the other Mac: commit and push, run `lm-sync` there, and start a new branch from the pushed one. The old branch takes no more commits.
- One Mac is the live Mac: the one whose metalm checkout has `ops.toml`. Only it runs launch agents, scheduled jobs, backups and auto-improve, and only it opens the live databases. On any other Mac use test data and sandbox servers, and print no launch agent to install. The exception is an app the owner has chosen to serve there (next rules).
- A served app runs on one Mac at a time. Which Mac is the owner's choice per app, and it may change, for example to the Mac whose checkout holds the code being changed. The app's tailnet port is the same number on every Mac, a row in each Mac's served-apps table.
- Before serving an app on a Mac, run `lm-serve-check <port>`: it asks every online Mac's `/health` on that port, so a running server is the flag and nothing else records who serves what. No other Mac answers: serve here. Another answers: ask the owner "open it there, or serve it here?" and do what they say. Their answer is the word `#tailscale-serve` asks for, for that app's port on this Mac.
- Serving here leaves the other Mac's server running; stopping it is the owner's (`#launch-agents`). Two servers never run on the same data (one shared database, the same working folder): ask the owner to stop the other first.
- Before handing out a link, check the Mac it names holds the data in question (the episode, the manuscript). An app's `/health` and its page name the Mac they run on.
- Moving a live job: the owner unloads it on the old Mac, its data moves, then the owner loads it on the new one. Never both at once.
- `.venv`, databases, `ops.toml` and `settings.local.json` are per Mac; neither git nor `lm-sync` carries them. Committed files name no home folder: use `~` or a setting.

## Credentials
- Each repo has its own OAuth client and token in its gitignored `.env` / `.config/` (token file mode 600); never reuse another repo's client or token.
- Minimal scopes (e.g. `gmail.modify`; Sheets `drive.file` so only self-created files are visible).
- Separate credentials for test and production (paper/live). Live requires an exact confirmation-phrase env var, not a boolean; a mismatch raises, never falls back.

## Repo secrets
(owner) A secret a workflow needs (a fine-grained PAT such as llmlm's `CONSUMERS_TOKEN`) is the owner's to create and set; agents never see or handle its value.
- The agent that introduces one asks for it in one message with the full recipe: the secret's name and the workflow that reads it; the token's kind and scope (which repos, which permissions, read-only unless the workflow writes, an expiry); the page to create it at (https://github.com/settings/personal-access-tokens); and the command to set it, `gh secret set NAME --repo owner/repo`, pasting the value at its prompt, never as an argument and never in chat.
- The check is `gh secret list --repo owner/repo`: name and date, never the value. A value that reached chat or a log is rotated and set again the same way.
- The repo's skill lists each secret with its scope, its workflow and the set command, so the next ask is a copy.
