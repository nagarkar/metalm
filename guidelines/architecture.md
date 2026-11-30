# Architecture

Scope: what a good design looks like — principles, OOAD patterns, concurrency, state machines, storage. Read before writing or reviewing a design. How to document it: `design.md`. Config vs state files: `coding.md`.

## Principles

### Surfaces and stores
- One typed API module holds behaviour; CLI, MCP, pages, skill are logic-free surfaces with a parity test (see coding.md). CLI first, with a skill from day one; an agent-driven workflow is never the primary tool; no business logic in prompts. MCP only when a shell-less client needs it.
- One store is the truth (SQLite on a single Mac); state never lives in two places; every surface reads and writes it through the API. No database until a query needs a join. Pages write through the same API as the CLI; enforce rules in the API, not by hiding UI.
- An entity in the store keeps its whole record there, never in files beside it (owner, 2026-11-26: "If I have something in the database, like an entity, like the beta reader, for instance, then anything about the beta reader, about, say, what messages you sent them, or what, why were they rejected, and things like that from a particular role, those kinds of things should be tracked on our end."). That covers every message sent and received (when, channel, a summary), every decision and its reason (approved, rejected, dropped, by whom), links to their profiles, and notes on who they are. It is recorded as it happens, including what is done by hand in a chat or a browser, and kept after the role ends. Purpose: "so that we can always go back and see if they are fit for some other role, or maybe we can mine that data to say, like, what could be useful for a different kind of job, like an ARC reader". So it is written against the entity (the person), not only the role, and in fields and rows another repo's query can read, not prose in a log file.
- Extension points are declared data (a registry entry, config line, layout): a new kind is an entry, never a branch in the orchestrator. Kinds with typed attributes live in a config table; adding one is a config edit; an unknown kind is allowed with a warning. Alternate input modes are parallel paths producing the same artifact.
- Producer and consumer never import each other; they meet at one hand-off. Never write into another system's state; reach it through one adapter. Reuse house patterns from sibling repos before proposing a library; name where the pattern lives. No forced code sharing: app-local first, shared package only when two consumers need the same behaviour today; but do not argue "small today" against reusing a rich existing system when growth is expected (a mutual dependency is acceptable for now).

### Deterministic over LLM
- The LLM has a short list of jobs (extract, draft, propose, explain); everything else is deterministic code. The LLM never invents parameters or types timestamps/links; it ranks or decides a value only under the gate below.
- Deterministic passes first, one tight model question last; the LLM receives their protected vocabulary as law; deterministic checks push on every change, generative work is pulled on request.
- Gate by consequence, not by who decided (owner) A model may settle a value on its own when all of these hold:
  - (a) it is a small enough decision that will not impact productivity or key use cases;
  - (b) the decision is logged as a routine (e.g. as a database hash update or a new entry); where possible, with confidence, model, prompt version and inputs, but these are not strictly necessary;
  - (c) it is marked as a model's decision, never misrepresented as a person's;
  - (d) a person can find it later and override it, and the override is recorded for later analysis and improvements.
- A person approves only before anything outbound (sent or published), anything that spends more than $0.50 in one request, and anything irreversible (permanent deletion, trades). Everything else is automated, and its risky parts are shown at the top of the review instead of blocked. Add a gate only after an incident shows the need, and record the incident next to the gate. A model may override a decision a person made when it has a reason; the override is recorded and listed in the review beside the original. (owner)
- Review the result, not the plan. Ask a person to judge what they can perceive (the edited video, the audio, the rendered page), never an intermediate representation (a cut list, a JSON plan, a config diff) they would have to execute in their head before giving feedback. (owner)
- Output outside the declared vocabulary is dropped and counted, never coerced.
- Extracted items carry a verbatim anchor matched against source; unmatched ones dropped and counted. Extraction is the index, source text the authority: citations may cite only loci that appeared upstream; import drops and counts the rest. The architecture survives a model change; no unlogged model call.

### History and identity
- History is immutable: committed revisions, evidence, decisions are append-only ledgers (who, when, why; reason required). Undo/restore writes forward as a new entry.
- Pick one history pattern per kind: master data mutable with a field-level change log by trigger; evidence append-only (date is the version); revisions as header + rows written only on commit; what-ifs computed, never stored.
- Evidence is withdrawn with a reason, never deleted. Derived values are computed, never stored; a contradiction raises. Persist only what cannot be reconstructed; caches key on every input that changes the result.
- Identity is a content hash of what was judged; approvals key on it, so cosmetic changes never reopen a gate and edits keep lineage (new hash → old hash). Recipe: SHA-256 of canonical JSON, fields sorted, id column excluded, type included; keys only name slots; renumbering never recomputes.
- Versions are immutable snapshots; movable tags (`final`) point to one; approvals travel across versions by content hash; never use versions as working directories.
- Author decisions are never lost in silence or regenerated underneath the author: stale ones stay visible until acknowledged; regeneration needs explicit `--force`. Every expert decision (rejection, correction, exemplar) is recorded as evidence and re-enters future prompts; never ask the same question twice. Never enforce a taste rule against the author; never auto-restore what the author removed.

### Provenance and facts
- Every fact carries provenance (source, date, producer: raw / deterministic / LLM / human). Unknown is recorded as UNKNOWN, never guessed; with no evidence the next action is "ask". Measure the material; config never overrides a measured fact. Evidence discipline for external claims: source URL, retrieval date, confidence tag; each finding says what it shapes; vendor claims with no stated method are low confidence; tool surveys record stars/last-push from the API with the date and flag tools that are not open source.
- Require agreement of independent sources (two of three signals; one proposes, another confirms).
- Author's words win: an author edit is approved on save and its provenance flips to human; show provenance mnemonics (e.g. B book, T thesaurus, H human, A model).
- Record facts and metadata from day one, before they matter (language, track fetched, suggested price), so a later decision is about data, not taste; a deferral states its reason.

### Workflow
- With no manual workflow to copy, automate industry-standard practice, not a bespoke style. Human review is a first-class pipeline stage with its own time budget.

### Workspace
- Runtime state lives outside the repo in one workspace dir (default `~/.<app>`, or a pointer in gitignored `.env`); project config stays in the repo.
- Only `setup` creates the workspace or writes the pointer. A missing workspace/DB/volume is a loud error; never mkdir or create an empty DB silently.

### Safety and failure
- Nothing outbound (send, upload, publish, order, or spend above $0.50) happens without an explicit command; print what will be sent and wait for `--live`; never decide on the owner's behalf.
- Degradation announces itself: fall back with a visible notice; partial failure skips the unit loudly and builds the rest.
- Never eager: worst-case damage bounded by construction; when in doubt leave content in. Safety in layers: structural invariants, a manifest of applied AND rejected actions, an LLM tripwire; risky items under the outbound, spend or irreversible gate default to REJECTED unless a human approves. When attribution is ambiguous, pause instead of acting (pausing is safe to get wrong; selling is not).
- Every hard guard is paired with a proposal channel; "settled" means the expert decides again, not never again.
- Earn complexity: simplest defensible start; no fallback for a condition that measurably does not occur; a fallback must cost nothing to keep alive.

## OOAD patterns (use when)
- Adapter: wrapping any external service behind a port.
- Strategy: several interchangeable algorithms/providers chosen by config (model per role, writer per format).
- Repository: one module owns reads/writes of a store; nothing else opens the DB or JSON directly.
- Command: each verb is a typed request object handled by the API; enables CLI/MCP/HTTP parity, logging, replay.
- Pipeline: ordered stages, each a pure-ish function from fingerprinted inputs to an atomically written artifact, with a skip guard.

## Active Objects (actors)

- Mechanism: isolated state, no shared memory, async event queue per object, run-to-completion handling of each event.
- Use when: orchestrating concurrent pipelines, decoupling components, removing mutexes and deadlocks.
- Leave alone: data-parallel array processing (queue overhead) and simple linear automation; a plain function or pipeline wins there.

## Hierarchical state machines (HSMs)

- Mechanism: nested UML statecharts; substates inherit parent transitions.
- Use when: state explosion threatens, behavior depends on context, or entry/exit must acquire and release resources strictly.
- Draw every HSM as a Mermaid `stateDiagram-v2` with composite states; the diagram and the code use the same state names.
- Leave alone: a two- or three-state flag; an enum is enough.
- How to design them (states, events, post or publish, commands, modes): `state-machines.md`.

## Patterns that complement actors and HSMs

- **Strategy:** inject stateless algorithms into states, so a state's logic stays independent of the algorithm.
- **Factory / Builder:** construct complex active objects and their nested HSMs before they start and are injected into the runtime.
- **Observer (pub/sub):** the event-routing layer. Actors subscribe to topics; the bus routes external async events into each actor's queue.

## Libraries

| Language | HSM | Actor runtime |
|---|---|---|
| Python | `transitions` (nested states), `miros` (QP port) | `miros`; or `asyncio` task + `Queue` per object |
| JS/TS | `XState` (SCXML-based, actors + HSMs) | `XState` |
| Rust | `statig`, `finny` | `Actix`, `Embassy` (embedded) |
| C/C++ | `QP/C`, `QP/C++` (embedded baseline) | same |

## Database selection

```mermaid
flowchart TD
  W{Primary workload?} -->|OLTP: write/fetch whole records| D{Deployment?}
  W -->|OLAP: aggregate few columns over millions of rows| C[Columnar: ClickHouse / DuckDB local]
  D -->|embedded, offline-first, single writer| S[SQLite]
  D -->|server, high concurrency, roles| P[PostgreSQL]
```

- Row-based (PostgreSQL, SQLite) to write or fetch whole records; column-based (ClickHouse; DuckDB when local) for aggregations over many rows and few columns.
- SQLite for embedded, offline-first, single-writer apps. A few local processes from sibling repos sharing one file under WAL still count: see `coding.md#sharing-one-database-between-repos`. PostgreSQL for high-concurrency server deployments needing strict ACID under many writers and role-based access.
- **Local vs managed:** local dev and prototypes default to SQLite in the app's workspace (`~/.<app>/`, see Workspace), never inside the repo. No Docker containers or background Postgres/MariaDB/Redis daemons unless the owner asks. Once an app has multiple users or is server-hosted, default to managed PostgreSQL (e.g. Supabase, Neon), connection string in `.env`, to offload backups, replication and failover; self-host only for data sovereignty or zero-latency edge needs.

## Relational design

Distilled from enterprise OSS practice (e.g. GitLab's database guidelines).

- **Normalize to 3NF, then stop.** Store each fact once. Denormalize only when a measured query profile demands it; record the measurement in the design doc.
- **Explicit names.** No ambiguous abbreviations: `user_session_id`, not `usid`; `created_at`, not `ts`.
- **Integrity in the database.** `CHECK` constraints, exact types, explicit `FOREIGN KEY` and `NOT NULL` wherever they apply (foreign keys also tell a future reader, human or model, how tables relate); application validation is not enough. SQLite: `STRICT` tables and `PRAGMA foreign_keys = ON` on every connection.
- **No wide tables with hot columns.** PostgreSQL writes an update as a new row version, so updating one hot column in a 50-column row copies all 50 and bloats the WAL. Split frequently updated or rarely read columns into 1-to-1 extension tables.
- **Views for frequent reads.** A frequent read path needing a join chain of more than 3 tables gets a flattened view (`CREATE VIEW vw_<name>`): one token-efficient target for agents and reports.
- **Index deliberately.** Only columns used in filters, joins and sorts. Over-indexing amplifies every write.
- **Batch and archive.** High-frequency updates go to a small working-set table, aggregated into the main table in batches to avoid lock contention. Partition large tables by date; archive stale data so indexes stay fast.
