# metalm

Engineering rules for the `*lm` repos, plus the skill that brings a repo into line.

| Path | What |
|---|---|
| `guidelines/index.md` | Always-loaded rules; every repo imports it |
| `guidelines/requirements.md` | Where and how to write requirements; issues vs markdown |
| `guidelines/design.md` | How to document and ratify a design; diagrams (Mermaid) |
| `guidelines/architecture.md` | What a good design looks like: principles, OOAD patterns, actors/HSMs, databases |
| `guidelines/coding.md` | Code shape, config vs state, agentic practice, token economy, CLI/skill/MCP |
| `guidelines/cli.md` | CLI verbs, help, completion, board, `setup` and `doctor` |
| `guidelines/testing.md` | Testing for autonomous agents; per-language toolchain |
| `guidelines/operations.md` | Served apps, launch agents, Tailscale, sandboxes |
| `guidelines/scheduling.md` | Scheduled and unattended work: launchd jobs, local scheduled tasks, cloud routines |
| `guidelines/ui.md` | Page layout and navigation, handing over UI, app icons (brand) |
| `guidelines/install-scripts.md` | How install scripts behave |
| `src/metalm_gendocs/`, `.pre-commit-hooks.yaml` | The `metalm-gendocs` pre-commit hook: generates `docs/generated/` from code |
| `bin/lm-sync`, `tools/lm_sync.py`, `tools/lm_sync_other_mac.py` | Brings every `*lm` checkout on a Mac level with GitHub, and keys, gitignored config and shared Claude notes level with the other Mac; warns about work that is only on one of them |
| `bin/lm-remote-test`, `tools/lm_remote_test.py` | Runs a repo's full test suite on another Mac over SSH and cleans up after itself |
| `bin/lm-serve-check`, `tools/lm_serve_check.py` | Says whether an app's page is already served on another of the owner's Macs, before it is served here |
| `bin/lm-keys`, `tools/lm_keys.py` | Tests the Anthropic key in every `*lm` repo's `.env`, and replaces it in all of them at once |
| `examples/` | Tested reference code cited by guidelines |
| `skills/metalm-setup/` | "Set up a repo" / "make the repo compliant with guidelines" |
| `docs/repos.md` | Which repos import metalm, and how each last checked out (written by `metalm-setup` phase 8) |
| `docs/generated/` | metalm-gendocs output for its own code (generated, never edited) |

## Install

```bash
./install.sh --dry-run
./install.sh
```

It symlinks `~/.claude/metalm`, `~/.claude/skills/metalm-setup`, and the `lm-sync`, `lm-remote-test`, `lm-keys`, `lm-serve-check` and `superlm-notify` commands (`~/.local/bin`) to this clone, and writes a marked block in `~/.claude/CLAUDE.md`. Update with `git pull`. Remove with `./install.sh --uninstall`.

A repo opts in by adding this line to its `CLAUDE.md` (`metalm-setup` does it):

```
@~/.claude/metalm/guidelines/index.md
```
