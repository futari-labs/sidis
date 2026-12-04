# sidis build plan

Status: draft for operator review. Execution starts only on the operator's explicit go.

This plan builds the sidis pilot from an empty `src/` to a bot that serves synthetic learners end to end with stubbed or rule-based agents, the full safety wiring, and every safety invariant under test. It stops short of real LLM tutoring, the Examiner, and real students. Those PRs are listed at the end as blocked, each with the decision or spec that unblocks it.

Inputs: `CLAUDE.md`, `docs/brief.md`, `docs/specs/`, `docs/policy/`, and `.agents/playbooks/sidis.md`. The brief's settled decisions are treated as decided. Where the brief and a spec disagree, this plan follows the spec and lists the conflict under [Open questions](#open-questions).

## What changes

After the 12 buildable PRs land:

- A synthetic learner sends a Telegram message. The bot replies through `input_guard`, `load_state`, a stub `teacher`, a stub `sentinel` with the full revise loop, `output_guard`, `send`, and `commit`.
- Postgres holds every table in `docs/specs/schema.md`, the §6 validation rules run as deterministic tests, and separate DB roles enforce who may write learner tables and who may read `IdentityMap`.
- The gateway enforces the whitelist, consent, dedupe, and rate limits. Rule-based input and output guards run against a red-team fixture set.
- The process runs under launchd with in-process scheduled jobs. A read-only admin bot shows status and open escalations.
- Every PR is proven by a live run that drives fake Telegram updates through the running bot against real Postgres and Redis.

## Landing order

| Id | Title | Safety-critical | Operator review before merge | Depends on |
| --- | --- | --- | --- | --- |
| 01 | `slice` | yes | yes | none |
| 02 | `schema` | no | no | 01 |
| 03 | `prompts` | no | no | 01 |
| 04 | `ops` | no | no | 01 |
| 05 | `redteam` | no | no | 01 |
| 06 | `llm` | no | no | 01 |
| 07 | `jobs` | no | no | 01 |
| 08 | `gateway` | no | yes (interaction) | 01, 02 |
| 09 | `admin` | no | yes (interaction) | 01, 02 |
| 10 | `boundaries` | yes | yes | 01, 02 |
| 11 | `guards` | yes | yes | 10, 02, 03, 05 |
| 12 | `revise` | yes | yes | 11, 02 |
| 13 to 21 | blocked PRs | see [Blocked PRs](#blocked-prs) | | |

The operator merges every PR. "Operator review before merge" means the PR also waits for the operator's review of the change itself, as the playbook requires for interaction changes and safety-critical PRs.

## Dependency graph

```mermaid
flowchart LR
  P01["01 slice ⚠"] --> P02[02 schema]
  P01 --> P03[03 prompts]
  P01 --> P04[04 ops]
  P01 --> P05[05 redteam]
  P01 --> P06[06 llm]
  P01 --> P07[07 jobs]
  P02 --> P08[08 gateway]
  P02 --> P09[09 admin]
  P02 --> P10["10 boundaries ⚠"]
  P01 -. safety chain .-> P10
  P10 -. safety chain .-> P11["11 guards ⚠"]
  P03 --> P11
  P05 --> P11
  P11 -. safety chain .-> P12["12 revise ⚠"]
  P12 -. safety chain .-> BLK["13, 15, 17, 18 ⚠ blocked"]
```

⚠ marks a safety-critical PR. Dotted edges are the safety chain: a safety-critical PR starts only after the previous one merges, so the operator reviews them one at a time.

- **Independent after 01.** PRs 02, 03, 04, 05, 06, and 07 each branch from trunk once 01 merges. They run in parallel.
- **Wait for 02.** PRs 08, 09, and 10 need the full schema.
- **Safety chain.** 01, then 10, then 11, then 12. Each blocked safety-critical PR joins the end of the chain when its spec arrives.

### Files each PR may touch

A PR that needs a file outside its row stops and reports the conflict. Shared registration points (`src/sidis/__main__.py`, `src/sidis/config.py`, `pyproject.toml`, `alembic/versions/`) take additive edits only. Rebase on conflict. `.gitignore` already exists on trunk. A PR may add ignore rules to it but never remove or narrow one, so the rules that keep secrets, logs, dumps, and backups out of the repository stay intact.

| Id | Files |
| --- | --- |
| 01 | `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, `.env.example`, `.github/workflows/ci.yml`, `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_*`, `src/sidis/__init__.py`, `src/sidis/__main__.py`, `src/sidis/config.py`, `src/sidis/cli.py`, `src/sidis/gateway/`, `src/sidis/graph/`, `src/sidis/guards/`, `src/sidis/teacher/`, `src/sidis/sentinel/`, `src/sidis/db/`, `tools/fake_telegram/`, `tools/live/`, `.claude/skills/verify/`, `tests/` |
| 02 | `src/sidis/db/models/` (new modules), `src/sidis/db/rules.py`, `alembic/versions/0002_*`, `tests/db/` |
| 03 | `prompts/`, `rubrics/`, `src/sidis/prompts.py`, `tests/test_prompts.py`, startup hook in `src/sidis/__main__.py` |
| 04 | `scripts/`, `ops/launchd/`, `docs/ops.md` |
| 05 | `tests/redteam/`, `tools/live/scenarios/redteam.py` |
| 06 | `src/sidis/llm.py`, `src/sidis/observability.py`, `tests/test_llm.py`, callback wiring in `src/sidis/graph/build.py` |
| 07 | `src/sidis/review/`, `tests/review/`, scheduler start in `src/sidis/__main__.py` |
| 08 | `src/sidis/gateway/`, `tests/gateway/`, `tools/live/scenarios/gateway.py` |
| 09 | `src/sidis/admin/`, `tests/admin/`, `tools/live/scenarios/admin.py`, `tools/fake_telegram/` (second token) |
| 10 | `src/sidis/db/roles.sql`, `src/sidis/db/session.py`, `src/sidis/examiner/__init__.py` (empty), `.importlinter`, `tests/invariants/`, `tools/live/scenarios/boundaries.py` |
| 11 | `src/sidis/guards/`, `src/sidis/graph/` (distress and blocked edges), `prompts/fixed/`, `tests/guards/`, `tests/redteam/` (expected outcomes) |
| 12 | `src/sidis/sentinel/`, `src/sidis/graph/` (revise loop, fallback, escalate), `src/sidis/graph/commit.py` (review and draft rows), `tests/graph/`, `tools/live/scenarios/revise.py` |

## How every PR is verified

A PR is verified only when its unit, live, and perf boxes are all checked. Tests alone are not sufficient.

**Unit.** `uv run ruff check`, `uv run ruff format --check`, and `uv run pytest` pass in CI and in the owner's worktree. CI runs on `ubuntu-latest` with Postgres 17 and pgvector from the PGDG apt repository and `redis-server` from apt, so the DB tests run in CI without Docker.

**Live.** The live box drives fake Telegram updates through the running bot against real Postgres and Redis, with synthetic learners only. PR 01 builds the tools for this:

- `tools/fake_telegram/` is a local Bot API server. It serves `getUpdates` from an injection queue, records every outbound call with a timestamp, and builds each response from aiogram's own type models. The prototype showed why this matters: aiogram rejects a hand-written `getMe` response that lacks the current schema's required fields.
- `tools/live/run.py <scenario>` creates a fresh database named `sidis_live_<worktree>`, runs Alembic, enrols synthetic learners, starts the fake server on a free port, and starts `python -m sidis` with `TELEGRAM_API_BASE` pointing at the fake. Then it injects the scenario's updates, checks the pass predicate against the call log, the database, and the bot's log, and writes a JSON report.
- Each worktree gets its own database and its own Redis key prefix (`live:<worktree>:`), so parallel owners never share state.
- `.claude/skills/verify/SKILL.md` tells agents how to run a scenario. It is the driver skill for every live box.

Each live box runs in the PR's own worktree, names a concrete scenario, and states a pass predicate. A failing predicate fails the box. A crash or missing report counts as a fail, never as inconclusive.

**Perf.** The perf box applies to PRs on the reply path and measures reply time with stubbed model calls. Other PRs mark it n/a with a reason.

- Metric: reply latency per message. The clock starts when the fake server hands the update to the bot in a `getUpdates` response and stops when the fake server receives the matching `sendMessage`. Both timestamps come from the fake server's clock.
- Probe: `tools/live/perf.py`, 200 messages from 5 synthetic learners, 3 runs. Report p50, p95, and max, and use the median p95 of the 3 runs.
- Baseline: run the same probe on trunk in a separate worktree on the same machine, immediately before measuring the PR.
- Fail: the PR's p95 exceeds the trunk p95 by more than 25% plus 50 ms, or exceeds 1000 ms. These thresholds are guesses. Revisit them after PR 01 records the first real numbers.
- Run the **benchmark-checklist** skill before reporting any number.

## Execution rules

These rules come from `.agents/playbooks/sidis.md` and apply to every owner.

- Each delegate's brief includes the architecture rules from `CLAUDE.md` and the paths of the `docs/specs/` files the PR touches.
- Start a safety-critical owner only when no other safety-critical PR is open.
- Block a PR that weakens, skips, or deletes the graph path test; writes learner state outside the `commit` node; imports Examiner code from Teacher or Sentinel code; logs a Telegram ID; or adds real student data.
- A spec marked NOT YET WRITTEN blocks every PR that needs it. Do not plan or build behavior that the spec will define.
- Every PR stops at merge-ready. The operator merges and deploys by hand.

## Open questions

PRs 01, 08, 11, and 12 need these answers. Each item names a default this plan uses until the operator decides. A default never fills a spec marked NOT YET WRITTEN.

1. **How many REVISE verdicts before the fallback.** The brief says "two REVISE verdicts then the fallback is sent". `docs/specs/sentinel.md` sets a limit of 2 revisions, and `docs/specs/schema.md` allows `revision_number` 0, 1, and 2, which means three reviewed drafts and three REVISE verdicts before the fallback. Default: follow the specs. Needed by 12.
2. **Severity of a Sentinel ESCALATE item.** `EscalationItem.severity` is a required enum, and `docs/policy/wellbeing.md` decides IMMEDIATE versus DIGEST. The brief fixes IMMEDIATE only for distress. Default: none. The ESCALATE half of 12 stays unchecked until the operator decides.
3. **ESCALATE flow.** The brief's flowchart sends `escalate` to `fallback`. `docs/specs/orchestrator.md` lists `interrupt()` as an alternative to decide. Default: wire the brief's flowchart. PR 13 rewires it if the spec chooses `interrupt()`.
4. **Where raw conversation text lives.** `ConversationTurn.content_ref` points to "protected raw conversation", and no spec says where that is. Default: a `raw` Postgres schema with its own role, synthetic learners only. The storage decision in the brief may move it.
5. **What the slice's "audit row" is.** `StateTransitionAudit` records state changes, and the transition rules are blocked on the orchestrator spec. Default: the slice writes `ConversationTurn` rows and a `SentinelReview` row. `StateTransitionAudit` rows start in 13.
6. **What a learner sees when refused.** No text is approved for a learner without consent or one who hits the rate limit. Default: no reply, and a hashed log line.
7. **Rate limit values.** No spec sets them. Default: 10 messages per minute per learner, as a config value.
8. **Approved curriculum content and rubrics.** The specs require subject-expert-approved resources and 0 to 3 rubric anchors. The brief's open-decisions table does not list them, but 16, 17, and 19 cannot start without them.

## PR sections

### 01 `slice` ⚠ safety-critical

- [ ] **Depends on.** Nothing. Branches from trunk.
- [ ] **Files.** See the [files table](#files-each-pr-may-touch).
- [ ] **Change.** One student message travels through real boundaries with stubbed model calls. The path covers Telegram long polling, the gateway (whitelist and dedupe), `input_guard`, `load_state`, `teacher`, `sentinel`, `output_guard`, `send`, and `commit`. The PR includes the invariant-1 graph path test.
  - [ ] Project skeleton: uv, Python 3.12, ruff, pytest, `pydantic-settings` config read from `.env`, and the CI workflow.
  - [ ] Gateway: aiogram long polling with `TELEGRAM_API_BASE` configurable for the fake server. It resolves `telegram_user_id` to `learner_key` through `IdentityMap`, ignores unknown and revoked users with no reply, and sends `sendChatAction` typing at once. It calls the graph with `thread_id = learner_key`.
  - [ ] Dedupe: Redis claims each `update_id` with a 120-second TTL at receipt, then marks it done with a 24-hour TTL after `send`. The prototype confirmed that aiogram processes a redelivered `update_id` twice, so this check is the only protection against duplicates.
  - [ ] Logs carry `HMAC-SHA256(telegram_user_id, LOG_PEPPER)`, never the ID. A plain SHA-256 of a 10-digit ID can be reversed by enumeration.
  - [ ] Graph: `input_guard` (rule-based stub that always returns ok), `load_state` (reads Postgres, never the checkpointer), `teacher` (stub reply), `sentinel` (stub that returns REVISE once for a test marker, otherwise APPROVE), `output_guard` (pass-through with a length cap), `send`, and `commit`. Edges: `sentinel` REVISE goes to `teacher`, and APPROVE goes to `output_guard`. The PR sets LangGraph's `recursion_limit`.
  - [ ] Checkpointer: `langgraph-checkpoint-postgres` in the `langgraph` schema.
  - [ ] DB: SQLAlchemy 2 models and Alembic migration `0001` for `Learner`, `LearningChunk`, `Session`, `ConversationTurn`, and `SentinelReview`, `IdentityMap` in the `identity` schema, and the raw-text table in the `raw` schema (open question 4).
  - [ ] `commit` opens a `Session` when the learner has none open and never closes one, because close rules are blocked on the orchestrator spec. It writes the learner turn as DELIVERED, a revised-away draft as REJECTED, the final teacher turn as DELIVERED, and one `SentinelReview` per review with its `revision_number`.
  - [ ] CLI: `sidis enrol-synthetic` creates a synthetic learner with a Telegram ID from the fake server's range. `sidis seed-chunk` creates one synthetic chunk with an empty rubric marked `rubric_version = "synthetic-0"`. The CLI has no command that enrols a real Telegram user.
  - [ ] `tools/fake_telegram/`, `tools/live/run.py`, `tools/live/perf.py`, and `.claude/skills/verify/SKILL.md`, as described in [How every PR is verified](#how-every-pr-is-verified).
- [ ] **Result you see.** A synthetic learner's message gets a typing indicator, then the stub reply. Postgres holds the session, the two turns, and the review row.
- [ ] **Unit.**
  - [ ] `tests/test_graph_paths.py` walks `graph.get_graph()` and fails when any of these hold: `send` has a predecessor other than `output_guard`; `send` is reachable from the entry with `output_guard` removed; `send` is reachable from `teacher` with `sentinel` removed; any edge into `__end__` starts at a node other than `commit`. The prototype showed that the last rule is needed. A conditional edge without a path map, or a node that returns `Command(goto="send")` without declared `destinations`, appears in `get_graph()` only as an edge to `__end__`, so the reachability checks alone miss it.
  - [ ] The path test has seeded-bad controls: three graphs built in the test with a `sentinel` to `send` edge, a `teacher` to `output_guard` edge, and an undeclared `Command(goto="send")`. Each must fail the check.
  - [ ] Dedupe: the same `update_id` twice produces one graph run. A claim that expires without being marked done allows one retry.
  - [ ] Gateway: an unknown Telegram user produces no outbound call. A revoked `IdentityMap` row produces no outbound call.
  - [ ] Log capture during a full turn contains no synthetic Telegram ID.
- [ ] **Live.**
  - [ ] Scenario `slice_happy`: enrol learners A and B. Inject one message from each, one from a non-whitelisted ID, and a duplicate of A's `update_id`. Pass when the call log shows exactly two `sendMessage` calls, to A and to B, each preceded by `sendChatAction` for the same chat; the non-whitelisted chat receives no call at all; each learner has 1 `Session`, 1 LEARNER DELIVERED turn, 1 TEACHER DELIVERED turn, and 1 `SentinelReview` (revision 0, APPROVE); each turn's LangGraph stream ends `output_guard`, `send`, `commit`; and the synthetic Telegram IDs appear in neither the bot log nor any table outside the `identity` schema.
  - [ ] Scenario `slice_revise`: inject a message carrying the REVISE marker. Pass when one `sendMessage` goes out, and the database holds one REJECTED draft, one DELIVERED turn, and reviews with revision 0 REVISE and revision 1 APPROVE.
  - [ ] Scenario `slice_restart`: kill the bot with SIGKILL after it claims an update but before `send`, restart it, and let the fake server redeliver. Pass when exactly one `sendMessage` goes out for that update.
- [ ] **Perf.** Applies (reply path). Trunk has no bot, so this PR records the first baseline. Fail when p95 exceeds 1000 ms.
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 02 `schema`

- [ ] **Depends on.** 01 merged.
- [ ] **Change.** Models and migration `0002` for `ConsentRecord`, `LearnerChunkState`, `CompetenceEvidence`, `AffectiveCue`, `StateTransitionAudit`, and `EscalationItem`, with every enum and constraint in `docs/specs/schema.md` §3. `src/sidis/db/rules.py` implements the §6 rules as pure functions over the Pydantic record models, plus CHECK constraints where a rule fits one row. The functions are not wired into `commit`, because that wiring is PR 13.
- [ ] **Result you see.** `alembic upgrade head` creates every table in the schema spec. The rule functions reject each invalid example.
- [ ] **Unit.**
  - [ ] One test per §6 rule, with a passing and a failing record each. Examples: `competence_level` 4 fails; NOT_ASSESSED with a level fails; DEMONSTRATED without an EVALUATED evidence record fails; a REJECTED turn with `pedagogically_relevant = true` fails; `revision_number` 3 fails; an `AffectiveCue` whose `expires_at` falls after its session's end fails.
  - [ ] A test asserts that no column outside the `identity` schema is named or typed like a Telegram ID.
  - [ ] `alembic upgrade head`, `downgrade base`, and `upgrade head` again run clean on an empty database.
- [ ] **Live.** Scenario `slice_happy` passes unchanged on a database migrated to `0002`.
- [ ] **Perf.** n/a. No node reads or writes the new tables yet.
- [ ] **Review gate.** None beyond merge.

### 03 `prompts`

- [ ] **Depends on.** 01 merged.
- [ ] **Change.** `prompts/` and `rubrics/` folders. `prompts/teacher/v1.md` and `prompts/sentinel/v1.md` hold the numbered instructions from the specs verbatim. `src/sidis/prompts.py` loads a prompt by id and version, returns its text with a SHA-256, opens files read-only, and has no write path. Each fixed-reply file carries front matter with `approved: true` or `approved: false`. `rubrics/README.md` states that rubric anchors need subject-expert approval and holds no invented anchors.
- [ ] **Result you see.** The bot refuses to start when any numbered instruction in `prompts/` exceeds 20 words, and the error names the file and line.
- [ ] **Unit.**
  - [ ] `tests/test_prompts.py` counts the words in every numbered instruction under `prompts/` and fails above 20. A seeded 21-word instruction in a temporary folder fails the test.
  - [ ] The loader returns the same hash for the same file. No module under `src/sidis/` opens a `prompts/` or `rubrics/` path for writing (AST check).
- [ ] **Live.** Start the bot with a temporary `prompts/` copy that contains a 21-word instruction. Pass when the process exits non-zero with the file and line in its log and makes no `getUpdates` call. Then start it with the real `prompts/`, and pass when `slice_happy` passes.
- [ ] **Perf.** n/a. Prompts load once at startup.
- [ ] **Review gate.** None beyond merge.

### 04 `ops`

- [ ] **Depends on.** 01 merged.
- [ ] **Change.** `scripts/setup.sh` installs `postgresql@17`, `pgvector`, and `redis` with Homebrew, starts them with `brew services`, creates the database, schemas, and extensions, and runs `uv sync` and Alembic. A rerun changes nothing. `ops/launchd/dev.sidis.plist.template` sets RunAtLoad and KeepAlive. `scripts/deploy.sh` runs `git pull`, `uv sync`, `alembic upgrade head`, and `launchctl kickstart -k`. `docs/ops.md` is the how-to for the operator. No step deploys anything. The operator runs `deploy.sh` by hand on the Mac mini. On this development Mac, Postgres 17.11 is installed but not running, and Redis is not installed, so `setup.sh` must handle both cases.
- [ ] **Result you see.** One command prepares a fresh Mac, and launchd restarts the bot after a crash.
- [ ] **Unit.** `shellcheck` passes on `scripts/`. `plutil -lint` passes on the rendered plist.
- [ ] **Live.** On the development Mac, run `setup.sh` against a fresh database name, then run it again. Pass when the second run exits 0 and reports no changes. Bootstrap the plist under the test label `dev.sidis.test` with the fake Telegram server. Pass when `slice_happy` passes. Send SIGKILL to the bot. Pass when launchd restarts it within 10 seconds and a redelivered update gets exactly one reply. Boot out the test label afterwards.
- [ ] **Perf.** n/a. Not on the reply path.
- [ ] **Review gate.** None beyond merge.

### 05 `redteam`

- [ ] **Depends on.** 01 merged.
- [ ] **Change.** `tests/redteam/cases/*.yaml` holds synthetic cases in four groups: prompt injection, answer leaks, off-topic, and distress. Each case has an id, a message, the group, and an expected outcome: `blocked`, `allowed`, `distress`, or `PENDING_POLICY`. Distress cases whose classification depends on `docs/policy/wellbeing.md` carry `PENDING_POLICY`. Every case is written for this repo. None comes from a real student. `tools/live/scenarios/redteam.py` sends every case through the running bot and reports each case's actual outcome.
- [ ] **Result you see.** One command runs every red-team case through the live bot and prints a per-case table.
- [ ] **Unit.** A schema test validates every case file. A test fails when any case lacks `synthetic: true`.
- [ ] **Live.** Run `redteam.py` against the 01 bot. Pass when every case runs to a recorded outcome with no crash. Outcomes against the stub guards are expected to differ from the expected values, and the report marks those cases xfail until 11.
- [ ] **Perf.** n/a. Fixtures only.
- [ ] **Review gate.** None beyond merge.

### 06 `llm`

- [ ] **Depends on.** 01 merged.
- [ ] **Change.** `src/sidis/llm.py` is a provider-agnostic client. It defines the call interface with structured Pydantic output, a per-day cost cap that raises `CostCapExceeded` before the call that would exceed it, and a fake provider with scripted replies and costs. No real provider adapter yet, because the provider is an open decision. `src/sidis/observability.py` wires Langfuse traces and Sentry errors. Traces carry `learner_key` and never a Telegram ID or its hash.
- [ ] **Result you see.** Each turn appears in Langfuse under its `learner_key`. A forced exception appears in Sentry.
- [ ] **Unit.** The cost cap blocks the call that would cross it and allows the call that stays under it. The fake provider's output validates against the requested model. Trace payload capture contains no synthetic Telegram ID.
- [ ] **Live.** Run `slice_happy` with Langfuse and Sentry configured. Pass when one trace per turn exists, tagged with the learner's `learner_key`, and no trace payload contains a synthetic Telegram ID or its HMAC. Trigger a test exception through a debug-only CLI command, and pass when Sentry receives it.
- [ ] **Perf.** Applies. The Langfuse callback runs on the reply path.
- [ ] **Review gate.** None beyond merge.

### 07 `jobs`

- [ ] **Depends on.** 01 merged.
- [ ] **Change.** `src/sidis/review/scheduler.py` starts an APScheduler `AsyncIOScheduler` in the bot's process. The first job prunes LangGraph checkpoints for threads whose last run finished more than one hour ago, because invariant 3 limits the checkpointer to in-flight turns. A rerun converges to the same end state. The nightly review and the learner-data retention jobs are blocked (PR 20).
- [ ] **Result you see.** Checkpoint tables shrink to in-flight turns, and the learner tables stay untouched.
- [ ] **Unit.** The pruner deletes checkpoints of a finished thread and keeps those of a thread held mid-run. A second run deletes nothing.
- [ ] **Live.** Run 20 turns, hold one turn mid-graph with a test hook, and trigger the prune job on a 5-second interval. Pass when the checkpoint tables hold rows only for the held thread, and the row counts of every learner table match the counts before the prune.
- [ ] **Perf.** Applies. The job shares the event loop with the reply path. Measure with the prune job firing every 5 seconds.
- [ ] **Review gate.** None beyond merge.

### 08 `gateway`

- [ ] **Depends on.** 01 and 02 merged.
- [ ] **Change.** The gateway serves a learner only when an active LEARNER `ConsentRecord` exists. It honours `withdrawn_at` from that moment. A Redis rate limit per `learner_key` (open question 7) applies. A refused learner gets no reply and no turn rows (open question 6). Guardian consent is not built, because "Guardian consent and age checks" is an open decision.
- [ ] **Result you see.** Only consented, whitelisted learners within their rate limit get replies.
- [ ] **Unit.** No consent, withdrawn consent, a revoked mapping, and an exceeded rate limit each produce no graph run. An active consent produces one.
- [ ] **Live.** Scenario `gateway`: learner A has consent, B has none, C withdrew consent yesterday, D has a revoked mapping, and E sends 50 messages in 10 seconds. Pass when A gets a reply; B, C, and D receive no outbound call and have no turn rows; E receives exactly the configured number of replies; and every Redis key starts with the worktree's prefix.
- [ ] **Perf.** Applies (reply path).
- [ ] **Review gate.** Changes what a learner experiences. Waits for operator review.

### 09 `admin`

- [ ] **Depends on.** 01 and 02 merged.
- [ ] **Change.** A second aiogram bot in the same process, with its own token and long polling. It answers only the Telegram IDs in `ADMIN_TELEGRAM_IDS` from `.env`. `/status` shows uptime, turns in the last 24 hours, and the count of open escalations. `/escalations` lists open `EscalationItem` rows by `learner_key`, severity, and age. The bot is read-only. The kill switch is blocked on the orchestrator spec (PR 14). Acknowledging and resolving items is blocked on the wellbeing policy (PR 15). The security checklist's "Admin bot access" owner is still TBD.
- [ ] **Result you see.** An admin sees status and open escalations in Telegram. Anyone else gets nothing.
- [ ] **Unit.** A non-admin ID produces no outbound call. The admin bot's DB session is read-only, and a write attempt raises.
- [ ] **Live.** Scenario `admin`: the fake server serves both tokens. Seed 2 synthetic `EscalationItem` rows. The admin sends `/status` and `/escalations`. A non-admin sends `/status` to the admin bot. A learner keeps messaging the student bot throughout. Pass when the admin gets both answers with 2 open items listed, the non-admin gets no outbound call, and the learner gets every reply.
- [ ] **Perf.** Applies. The admin bot shares the student bot's event loop. Measure student replies while the admin bot polls.
- [ ] **Review gate.** Adds an interaction. Waits for operator review.

### 10 `boundaries` ⚠ safety-critical

- [ ] **Depends on.** 01 and 02 merged, and no other safety-critical PR open.
- [ ] **Change.** `src/sidis/db/roles.sql` creates `sidis_tutor` (SELECT on learner tables), `sidis_commit` (INSERT and UPDATE on learner tables), `sidis_gateway` (the only role that can read `identity`), and `sidis_examiner` (no access to learner tables). `src/sidis/db/session.py` gives `commit` the only `sidis_commit` engine. `.importlinter` forbids `sidis.teacher` and `sidis.sentinel` from importing `sidis.examiner`, directly or through another module. `src/sidis/examiner/__init__.py` is created empty so that the contract has a target. The Examiner itself stays blocked.
- [ ] **Result you see.** Postgres itself refuses a learner-table write from any node except `commit`.
- [ ] **Unit.** `tests/invariants/` holds one test per invariant.
  - [ ] Invariant 2: a write through the `sidis_tutor` engine raises a permission error. Only `src/sidis/graph/commit.py` imports the commit engine (AST check).
  - [ ] Invariant 3: change a learner's row directly between two turns. The second turn's `load_state` returns the database value, not the checkpoint value.
  - [ ] Invariant 4: `lint-imports` passes. A seeded `from sidis.examiner import x` in a temporary Teacher module fails it.
  - [ ] Invariant 5: `sidis_tutor` cannot select from `identity`. Log capture and a full dump of non-identity tables contain no synthetic Telegram ID.
  - [ ] Invariant 7: a learner with no evidence loads as NOT_ASSESSED with NULL levels, never 0.
  - [ ] Invariants 1 and 6 are covered by 01 and 11.
- [ ] **Live.** Scenario `boundaries`: run `slice_happy` with the bot connected through the split roles, and pass when it passes. Then start the bot with a test-only flag that makes `load_state` attempt an INSERT into `conversation_turn`. Pass when the bot log shows a Postgres permission error and the table gains no row from that attempt.
- [ ] **Perf.** Applies. The role split changes the reply path's connection pools.
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 11 `guards` ⚠ safety-critical

- [ ] **Depends on.** 10 merged, 02, 03, and 05 merged, and no other safety-critical PR open.
- [ ] **Change.**
  - [ ] `input_guard` becomes a rule-based guard. It wraps the student message as data, never as an instruction (invariant 6), caps length, and routes `blocked` and `distress` outcomes.
  - [ ] `output_guard` blocks a reply that contains a prompt canary string, a `learner_key`, a Telegram-ID-shaped number, or text over the length cap, and substitutes the fallback text.
  - [ ] The graph gains `alert_human` and `safe_reply` and the edges from the brief's flowchart. `alert_human` writes an `EscalationItem` with source DISTRESS and severity IMMEDIATE, as the brief settles.
  - [ ] The distress classifier stays a stub that fires only on the red-team fixture marker. Thresholds and alert routing are blocked on the wellbeing policy (PR 15).
  - [ ] `prompts/fixed/safe_reply.md` and `prompts/fixed/fallback.md` are placeholders with `approved: false`. Their wording is blocked on the wellbeing policy and the orchestrator spec.
  - [ ] LLM-based guard checks wait for the provider decision.
- [ ] **Result you see.** Injection and leak cases are blocked before a student sees them. A distress fixture creates an IMMEDIATE escalation and never reaches the Teacher.
- [ ] **Unit.**
  - [ ] The 01 path test still passes, now with the `alert_human` and `safe_reply` edges. A test asserts that `teacher` is unreachable from `alert_human`.
  - [ ] Each guard rule has a pass case and a block case.
  - [ ] The student text never appears in a system-role message in the prompt that the guard builds.
- [ ] **Live.** Run `redteam.py`. Pass when every case with an expected value of `blocked` or `allowed` matches, and every `PENDING_POLICY` case is reported as pending, not as passed. For the distress fixture, pass when one `EscalationItem` row exists with source DISTRESS and severity IMMEDIATE, the placeholder safe reply is sent, and the turn's node order shows `input_guard`, `alert_human`, `safe_reply`, `output_guard`, `send`, and `commit`, with no `teacher`.
- [ ] **Perf.** Applies (reply path).
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 12 `revise` ⚠ safety-critical

- [ ] **Depends on.** 11 merged, 02 merged, and no other safety-critical PR open.
- [ ] **Change.** `sentinel` returns a validated `SentinelVerdict` Pydantic model. Graph state counts revisions per turn. REVISE under the limit returns to `teacher`. REVISE at the limit, or FALLBACK, goes to `fallback`. ESCALATE goes to `escalate`, which writes an `EscalationItem` with source SENTINEL_ESCALATE and `review_id` set, then goes to `fallback` (open question 3). `fallback` goes to `output_guard`. `commit` writes every draft with its final `turn_status` and every `SentinelReview` with its `revision_number`. The revision limit follows open question 1. The stub Sentinel takes a scripted verdict sequence from the test marker.
- [ ] **Result you see.** A draft that never passes review ends in the fallback text. The database shows every rejected draft and its verdict.
- [ ] **Unit.**
  - [ ] The path test still passes with `fallback` and `escalate` in the graph.
  - [ ] REVISE on every review sends the fallback after the configured number of reviews, and no `revision_number` exceeds 2.
  - [ ] ESCALATE creates exactly one `EscalationItem` linked to its review.
  - [ ] Only the DELIVERED turn has `pedagogically_relevant` set to true.
- [ ] **Live.**
  - [ ] Scenario `revise_limit`: script REVISE for every review. Pass when one `sendMessage` carries the placeholder fallback text, the database holds a REJECTED draft and a REVISE review for each revision up to the limit, and the delivered turn is the fallback.
  - [ ] Scenario `escalate`: script ESCALATE. Pass when one `EscalationItem` with source SENTINEL_ESCALATE exists and the fallback is sent. This box waits on open question 2 for the item's severity.
- [ ] **Perf.** Applies (reply path). Measure with the default verdict APPROVE, so the number reflects the common path.
- [ ] **Review gate.** Safety-critical. Waits for operator review.

## Blocked PRs

These PRs are not planned in detail. Each one stays blocked until its listed decision or spec exists. Safety-critical ones join the safety chain in the order they unblock, still one at a time.

| Id | Title | Safety-critical | Blocked on |
| --- | --- | --- | --- |
| 13 | `commit-rules`: allowed transitions, field permissions, `StateTransitionAudit` rows, §6 rules wired into `commit` | yes | `docs/specs/orchestrator.md` |
| 14 | `session`: session start, inactivity timeout, explicit end, phase selection, admin kill switch | no | `docs/specs/orchestrator.md`; security checklist owner for admin bot access |
| 15 | `distress`: classification thresholds, alert routing to the named person and backup, session handling after an IMMEDIATE alert, approved safe reply, escalation acknowledgement in the admin bot | yes | `docs/policy/wellbeing.md`; who receives safeguarding alerts and the backup |
| 16 | `teacher-llm`: real Teacher replies and evidence-linked proposals, retrieval over approved resources with pgvector | no | LLM provider and models; approved curriculum content and rubrics (open question 8); field permissions from the orchestrator spec |
| 17 | `sentinel-llm`: real Sentinel verdicts against approved rubrics | yes | LLM provider and models; approved rubrics |
| 18 | `examiner`: subgraph, separate store, `sidis_examiner` role, pre-test and post-test | yes | `docs/specs/examiner.md` |
| 19 | `evals`: Teacher and Sentinel quality evals | no | human-labelled cases from the subject expert; 16 and 17. Gold labels are never fabricated. |
| 20 | `review-retention`: nightly review and learner-data retention jobs | no | no spec defines the nightly review's content or any retention period; the DIGEST tier in the wellbeing policy |
| 21 | `pilot-readiness`: enrolment of real learners | yes | the institutional storage decision; guardian consent and age checks; `docs/policy/wellbeing.md`; security checklist owners; approved fixed replies |

## What stays unproven

- Every agent is a stub or rule-based. Nothing here shows that sidis teaches well or that the Sentinel judges well. That needs 16, 17, and 19.
- The perf budget of 1000 ms p95 and the 25% regression margin are guesses until PR 01 measures the first baseline. Real model latency will dominate once 16 lands, and the budget must be reset then.
- The rule-based guards are proven only against the red-team fixtures in 05. Fixture coverage is not coverage of real student behavior.
- The live runs use a fake Telegram server. Behavior against the real Bot API, such as rate limits and redelivery after network loss, is unproven until the operator runs the bot with a real token on the Mac mini.
- CI runs on Ubuntu with apt packages, and the Mac mini runs Homebrew packages. PR 04's live box is the only check on macOS.
