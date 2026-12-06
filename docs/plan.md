# sidis build plan

Status: draft for operator review. Execution starts only on the operator's explicit go.

This plan builds the sidis pilot from an empty `src/` to a bot that serves synthetic learners and operator test accounts end to end with stubbed or rule-based agents, the full safety wiring, crash recovery, and every safety invariant under test. It stops short of real LLM tutoring, the Examiner, and real students. Those PRs are listed at the end as blocked, each with the decision or spec that unblocks it.

Inputs: `CLAUDE.md`, `docs/brief.md`, `docs/specs/`, `docs/policy/`, and `.agents/playbooks/sidis.md`. The brief's settled decisions are treated as decided. Where the brief and a spec disagree, this plan follows the spec. [Decisions](#decisions) records the operator's answers, and [Open questions](#open-questions) lists what is still open.

## What changes

After the 16 buildable PRs land:

- A synthetic learner sends a Telegram message. The bot replies through `input_guard`, `load_state`, a stub `teacher`, a stub `sentinel` with the full revise loop, `output_guard`, `send`, and `commit`.
- A message is never lost to a process crash after the bot receives it, and a crash after `send` never produces a second reply or a missing database record. One narrow window can produce a duplicate reply. [PR 01](#what-happens-to-a-message-in-flight-during-a-crash) states every case.
- A turn that fails is retried 3 times with backoff. If it still fails, the bot logs it, stops retrying, and moves on to the learner's next message. A reply that Telegram never received is recorded as UNDELIVERED. A database error is logged as its type and SQLSTATE only, so no row value reaches the log.
- The operator can enrol their own Telegram account as a tester and message the real bot. Enrolment accepts only the IDs in `ADMIN_TELEGRAM_IDS`.
- Postgres holds every table in `docs/specs/schema.md`, the §6 validation rules run as deterministic tests, and separate DB roles enforce who may write learner tables and who may read `IdentityMap`.
- The gateway enforces the whitelist, consent, dedupe, and rate limits. Rule-based input and output guards run against a red-team fixture set.
- The process runs under launchd with in-process scheduled jobs. A read-only admin bot shows status and open escalations.
- Every PR is proven by a live run that drives fake Telegram updates through the running bot against real Postgres and Redis.

## Landing order

| Id | Title | Safety-critical | Operator review before merge | Depends on |
| --- | --- | --- | --- | --- |
| 01 | `slice` | yes | yes | none |
| 23 | `logging` | no | no | 01 |
| 02 | `schema` | no | no | 01, 23 |
| 03 | `prompts` | no | no | 01 |
| 04 | `ops` | no | no | 01 |
| 05 | `redteam` | no | no | 01 |
| 06 | `llm` | no | no | 01 |
| 07 | `jobs` | no | no | 01 |
| 24 | `worker-retry` | no | yes (operator asked) | 01 |
| 13 | `tester` | no | yes (interaction, real identity) | 01, 02 |
| 08 | `gateway` | no | yes (interaction) | 01, 02 |
| 09 | `admin` | no | yes (interaction) | 01, 02, 13 |
| 26 | `recovery` | no | yes (operator asked) | 01, 24 |
| 25 | `undelivered` | yes | yes | 01, 02 |
| 10 | `boundaries` | yes | yes | 25, 02 |
| 27 | `grants` | yes | yes | 10 |
| 11 | `guards` | yes | yes | 27, 02, 03, 05 |
| 12 | `revise` | yes | yes | 11, 02 |
| 28 | `markers` | yes | yes | 12 |
| 29 | `anthropic` | no | no | 06 |
| 30 | `db-hygiene` | no | no | 02 |
| 31 | `hygiene` | no | no | 24 |
| 32 | `independent-performance` | no | no | 30 |
| 14 to 22 | blocked PRs | see [Blocked PRs](#blocked-prs) | | |

PR 13 was added after the first draft. PRs 23, 24, and 25 were added on 2026-12-05 from issues #6 to #12. Each keeps its id so that the other ids stay stable. PR 13 lands before 09. PR 23 lands before 02, because 02 adds the first CHECK constraints and 23 keeps their violation details out of the log. PR 25 lands after 02 so that its migration stacks on 02's, and it takes the next place in the safety chain, before 10. PR 26 was added on 2026-12-05 from issue #33 at the operator's request. It lands after 24, which owns `src/sidis/gateway/recovery.py` until it merges. PR 27 was added on 2026-12-05 from issue #37 at the operator's request. It takes the next place in the safety chain, after 10 and before 11. PRs 28 to 31 were added on 2026-12-06 at the operator's request, after PR 12 merged: 28 from issue #43, takes the next place in the safety chain; 29 adds the provider adapter the operator chose; 30 and 31 close the small issues #11, #17, #18, #22, #26 and #27. 29, 30 and 31 run in parallel with 28. PR 32 was added on 2026-12-06 from the operator's decision on PR 30's verdict (https://github.com/futari-labs/sidis/pull/46#issuecomment-7454425252). It lands after 30, which added the HIGH-assistance rule it replaces.

The operator merges every PR. "Operator review before merge" means the PR also waits for the operator's review of the change itself, as the playbook requires for interaction changes and safety-critical PRs.

## Dependency graph

```mermaid
flowchart LR
  P01["01 slice ⚠"] --> P23[23 logging]
  P23 --> P02[02 schema]
  P01 --> P24[24 worker-retry]
  P01 --> P03[03 prompts]
  P01 --> P04[04 ops]
  P01 --> P05[05 redteam]
  P01 --> P06[06 llm]
  P01 --> P07[07 jobs]
  P02 --> P13[13 tester]
  P02 --> P08[08 gateway]
  P13 --> P09[09 admin]
  P24 --> P26[26 recovery]
  P02 --> P25["25 undelivered ⚠"]
  P02 --> P10["10 boundaries ⚠"]
  P01 -. safety chain .-> P25
  P25 -. safety chain .-> P10
  P10 -. safety chain .-> P27["27 grants ⚠"]
  P27 -. safety chain .-> P11["11 guards ⚠"]
  P03 --> P11
  P05 --> P11
  P11 -. safety chain .-> P12["12 revise ⚠"]
  P12 -. safety chain .-> P28["28 markers ⚠"]
  P28 -. safety chain .-> BLK["14, 16, 18, 19, 22 ⚠ blocked"]
  P06 --> P29[29 anthropic]
  P02 --> P30[30 db-hygiene]
  P24 --> P31[31 hygiene]
```

⚠ marks a safety-critical PR. Dotted edges are the safety chain: a safety-critical PR starts only after the previous one merges, so the operator reviews them one at a time.

- **Independent after 01.** PRs 23, 02, 03, 04, 05, 06, 07, and 24 each branch from trunk once 01 merges. They run in parallel. PR 02 may be built before 23 merges, but it lands after 23: its owner rebases onto a trunk that contains 23 before merge prep.
- **Wait for 02.** PRs 13, 08, 25, and 10 need the full schema. PR 09 also waits for 13, because 13 adds `ADMIN_TELEGRAM_IDS`.
- **Wait for 24.** PR 26 changes the recovery decision that PR 24 also edits.
- **Safety chain.** 01, then 25, then 10, then 27, then 11, then 12, then 28. Each blocked safety-critical PR joins the end of the chain when its spec arrives.

### Files each PR may touch

A PR that needs a file outside its row stops and reports the conflict. Shared registration points (`src/sidis/__main__.py`, `src/sidis/config.py`, `pyproject.toml`, `alembic/versions/`) take additive edits only. Rebase on conflict. `.gitignore` already exists on trunk. A PR may add ignore rules to it but never remove or narrow one, so the rules that keep secrets, logs, dumps, and backups out of the repository stay intact.

| Id | Files |
| --- | --- |
| 01 | `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore` (additions only), `.env.example`, `.github/workflows/ci.yml`, `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_*`, `src/sidis/__init__.py`, `src/sidis/__main__.py`, `src/sidis/config.py`, `src/sidis/cli.py`, `src/sidis/crashpoints.py`, `src/sidis/gateway/`, `src/sidis/graph/`, `src/sidis/guards/`, `src/sidis/teacher/`, `src/sidis/sentinel/`, `src/sidis/db/`, `src/sidis/admin/enrol.py`, `tools/fake_telegram/`, `tools/live/`, `.claude/skills/verify/`, `tests/` |
| 23 | `src/sidis/logsafe.py`, one registration call in `src/sidis/gateway/app.py` and `src/sidis/__main__.py`, a startup guard in `src/sidis/config.py`, the test-only setting registry in `src/sidis/crashpoints.py`, `tools/live/env.py` (marks live runs), `tests/test_logsafe.py`, `tests/test_test_only_settings.py`, `tools/live/scenarios/logsafe.py` |
| 02 | `src/sidis/db/models/` (new modules), `src/sidis/db/rules.py`, `alembic/versions/0002_*`, `tests/db/` |
| 03 | `prompts/`, `rubrics/`, `src/sidis/prompts.py`, `tests/test_prompts.py`, startup hook in `src/sidis/__main__.py` |
| 04 | `scripts/`, `ops/launchd/`, `ops/redis/`, `docs/ops.md` |
| 05 | `tests/redteam/`, `tools/live/scenarios/redteam.py` |
| 06 | `src/sidis/llm.py`, `src/sidis/observability.py`, `tests/test_llm.py`, callback wiring in `src/sidis/graph/build.py` |
| 07 | `src/sidis/review/`, `tests/review/`, scheduler start in `src/sidis/__main__.py` |
| 24 | `src/sidis/gateway/workers.py`, `src/sidis/gateway/recovery.py`, `src/sidis/gateway/inbox.py`, retry settings in `src/sidis/config.py`, one fault hook in `src/sidis/crashpoints.py`, `tests/gateway/test_retry.py`, `tools/live/scenarios/retry.py` |
| 13 | `src/sidis/admin/enrol.py`, `src/sidis/gateway/testers.py`, one call in `src/sidis/gateway/whitelist.py`, `ADMIN_TELEGRAM_IDS` in `src/sidis/config.py` and `.env.example`, `tests/tester/`, `tools/live/scenarios/tester.py`, `docs/testing-with-telegram.md` |
| 08 | `src/sidis/gateway/consent.py`, the rate count in `src/sidis/gateway/inbox.py`, the consent re-check in `src/sidis/gateway/turns.py`, one call each in `src/sidis/gateway/whitelist.py`, `consent_allows_service` in `src/sidis/db/rules.py`, `tests/gateway/`, `tools/live/scenarios/gateway.py` |
| 26 | `src/sidis/gateway/recovery.py`, one crash point in `src/sidis/crashpoints.py` and its call site, `tests/gateway/test_recovery.py`, `tools/live/scenarios/crash.py` (one added row) |
| 09 | `src/sidis/admin/bot.py`, `src/sidis/admin/views.py`, `tests/admin/`, `tools/live/scenarios/admin.py`, `tools/fake_telegram/` (second token) |
| 25 | `docs/specs/schema.md`, `docs/specs/CHANGES.md`, `alembic/versions/0003_*`, the `turn_status` enum in `src/sidis/db/`, `src/sidis/db/rules.py` (one rule), `src/sidis/gateway/handlers.py` (`deliver`), `src/sidis/graph/build.py` (`send`), `src/sidis/graph/state.py`, `src/sidis/graph/commit.py`, `tools/fake_telegram/` (a refusal mode), `tests/graph/test_undelivered.py`, `tools/live/scenarios/undelivered.py` |
| 10 | `src/sidis/db/roles.sql`, `src/sidis/db/session.py`, `src/sidis/examiner/__init__.py` (empty), `.importlinter`, `tests/invariants/`, `tools/live/scenarios/boundaries.py`, `tools/live/blobs.py`, `tests/tools/test_blob_leaks.py` |
| 27 | `tests/acl.py`, `tests/conftest.py` (the session guard), `alembic/versions/0007_*`, `tests/invariants/test_role_matrix.py`, `tests/invariants/` (seeded controls), the PR 10 grant list in `docs/plan.md`, `docs/ops.md` (role table) |
| 11 | `src/sidis/guards/`, `src/sidis/graph/` (distress and blocked edges), `src/sidis/crashpoints.py` (one added point), `prompts/fixed/`, `tools/live/scenarios/redteam.py`, `tests/redteam/markers.py`, `tests/guards/`, `tests/redteam/` (expected outcomes) |
| 28 | `src/sidis/crashpoints.py` (the test-only registry), `src/sidis/config.py` (one flag), `src/sidis/sentinel/stub.py`, `src/sidis/guards/input_guard.py` (the distress marker check), `src/sidis/guards/markers.py`, `src/sidis/gateway/turns.py` (the abandon-time distress check), `tools/live/` (scenarios set the flag), `tests/` |
| 29 | `src/sidis/llm.py`, the provider settings in `src/sidis/config.py` and `.env.example`, `pyproject.toml`, `uv.lock`, `tests/test_llm.py`, `tools/live/anthropic_smoke.py` |
| 30 | `alembic/versions/` (new migrations only), `src/sidis/db/rules.py`, `src/sidis/db/models/`, `tests/db/` |
| 31 | `tools/live/` (temp workdirs, report call lists, `slice_happy`), `src/sidis/prompts.py`, `src/sidis/gateway/turns.py` and `src/sidis/gateway/recovery.py` (cap edge cases), `scripts/setup.sh`, `docs/ops.md`, `tests/` |
| 32 | `alembic/versions/0010_*`, `src/sidis/db/rules.py`, `src/sidis/db/models/learner_tables.py`, `tests/db/`, `docs/plan.md` |
| 12 | `src/sidis/sentinel/`, `src/sidis/graph/` (revise loop, fallback, escalate), `src/sidis/graph/commit.py` (review and draft rows), `tests/graph/`, `tools/live/scenarios/revise.py` |

## How every PR is verified

A PR is verified only when its unit, live, and perf boxes are all checked. Tests alone are not sufficient.

**Unit.** `uv run ruff check`, `uv run ruff format --check`, and `uv run pytest` pass in CI and in the owner's worktree. CI runs on `ubuntu-latest` with Postgres 17 and pgvector from the PGDG apt repository and `redis-server` from apt, so the DB tests run in CI without Docker.

**Live.** The live box drives fake Telegram updates through the running bot against real Postgres and Redis, with synthetic learners only. PR 01 builds the tools for this:

- `tools/fake_telegram/` is a local Bot API server. It builds each response from aiogram's own type models. The first prototype showed why this matters: aiogram rejects a hand-written `getMe` response that lacks the current schema's required fields.
- The fake server models Telegram's update retention. It keeps an update until a `getUpdates` call carries an `offset` greater than that update's `update_id`. A `getUpdates` call with no `offset`, which is what a freshly started process sends, returns every unconfirmed update. The server can return several updates in one response, and it records every call with a timestamp.
- `tools/live/run.py <scenario>` creates a fresh database named `sidis_live_<worktree>`, runs Alembic, enrols synthetic learners, starts the fake server on a free port, and starts `python -m sidis` with `TELEGRAM_API_BASE` pointing at the fake. Then it injects the scenario's updates, checks the pass predicate against the call log, the database, Redis, and the bot's log, and writes a JSON report. A scenario can kill and restart the bot process, and the fake server's retained updates survive the restart.
- `src/sidis/crashpoints.py` defines named crash points as a closed `Literal` type. `crashpoint("after_send")` calls `os._exit(137)` when `SIDIS_CRASH_AT` names that point, and does nothing otherwise. `os._exit` loses memory and sockets the same way SIGKILL does. A unit test fails if `.env.example` or the launchd plist sets `SIDIS_CRASH_AT`.
- Each worktree gets its own database and its own Redis key prefix (`live:<worktree>:`), so parallel owners never share state.
- `.claude/skills/verify/SKILL.md` tells agents how to run a scenario. It is the driver skill for every live box.

Each live box runs in the PR's own worktree, names a concrete scenario, and states a pass predicate. A failing predicate fails the box. A crash that the scenario did not request, or a missing report, counts as a fail, never as inconclusive.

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

## Decisions

The operator answered the first draft's open questions 1 to 7 on 2026-12-04.

1. **Revise limit.** Follow the specs. A turn's drafts are reviewed with `revision_number` 0, 1, and 2. A REVISE on draft 2 sends the fallback, so the fallback follows three REVISE verdicts. `docs/brief.md` now says the same.
2. **Severity of a Sentinel ESCALATE item.** DIGEST.
3. **ESCALATE flow.** Wire the brief's flowchart, where `escalate` goes to `fallback`. PR 14 rewires it if the orchestrator spec chooses `interrupt()`.
4. **Raw conversation text.** A `raw` Postgres schema with its own role, synthetic learners and testers only. The storage decision in the brief may move it. In-flight message text also sits in the Redis inbox until its turn commits, as PR 01 describes. Because PR 04 turns on Redis persistence, that text is also written to the Redis append-only file on disk until Redis compacts the file.
5. **The slice's audit row.** The slice writes `ConversationTurn` rows and a `SentinelReview` row. `StateTransitionAudit` rows start in PR 14.
6. **What a refused learner sees.** No reply, and a hashed log line.
7. **Rate limit values.** 10 messages per minute per learner, as a config value.

The operator decided question 9 on 2026-12-04, when execution started.

9. **Who writes the enrolment tables.** The header of `docs/specs/schema.md` says that only the `commit` node writes its tables, and those include `Learner`, `ConsentRecord`, and `IdentityMap`. Enrolment is a researcher action outside any turn, and `ConsentRecord.recorded_by` names a researcher. `src/sidis/admin/enrol.py` writes those three tables under its own `sidis_enrol` DB role, and `commit` writes every other learner table. The invariant-2 test in PR 10 names exactly these two writers.

The operator decided item 10 on 2026-12-05, when PRs 23, 24, and 25 were added.

10. **Follow-up fixes from PR 01's verification.** Issues #12 and #9 become PR 23, which lands before 02. Issues #6, #7, and #10 become PR 24: a failed turn is retried 3 times with backoff, then logged and abandoned, and the worker moves to the learner's next message, with no new student-facing text. Issue #8 becomes PR 25, safety-critical: `turn_status` gains the value UNDELIVERED in `docs/specs/schema.md`, and a reply that was never sent is recorded with it. The `tools/live/blobs.py` item of issue #11 moves into PR 10. The rest of #11 stays open.

## Open questions

8. **Approved curriculum content and rubrics.** The specs require subject-expert-approved resources and 0 to 3 rubric anchors. The brief's open-decisions table does not list them, but 17, 18, and 20 cannot start without them.

## PR sections

### 01 `slice` ⚠ safety-critical

- [ ] **Depends on.** Nothing. Branches from trunk.
- [ ] **Files.** See the [files table](#files-each-pr-may-touch).
- [ ] **Change.** One student message travels through real boundaries with stubbed model calls. The path covers Telegram long polling, the gateway (whitelist and dedupe), `input_guard`, `load_state`, `teacher`, `sentinel`, `output_guard`, `send`, and `commit`. The PR includes the invariant-1 graph path test and crash recovery. It lands as the ordered commits below, and each commit passes CI on its own.
  - [ ] **Commit 1: skeleton.** uv, Python 3.12, ruff, pytest, `pydantic-settings` config read from `.env`, and the CI workflow.
  - [ ] **Commit 2: database.** SQLAlchemy 2 models and Alembic migration `0001` for `Learner`, `LearningChunk`, `Session`, `ConversationTurn`, and `SentinelReview`, `IdentityMap` in the `identity` schema, and the raw-text table in the `raw` schema. `learner_key` values carry a kind prefix, `syn_` for synthetic learners, parsed into a `LearnerKind` enum. `src/sidis/admin/enrol.py` and the CLI command `sidis enrol-synthetic` create a synthetic learner with a Telegram ID from the fake server's range. `sidis seed-chunk` creates one synthetic chunk with an empty rubric marked `rubric_version = "synthetic-0"`. No command enrols a student.
  - [ ] **Commit 3: graph and path test.** `input_guard` (rule-based stub that always returns ok), `load_state` (reads Postgres, never the checkpointer), `teacher` (stub reply), `sentinel` (stub that returns REVISE once for a test marker, otherwise APPROVE), `output_guard` (pass-through with a length cap), `send`, and `commit`. Edges: `sentinel` REVISE goes to `teacher`, and APPROVE goes to `output_guard`. The graph sets LangGraph's `recursion_limit`. The checkpointer is `langgraph-checkpoint-postgres` in the `langgraph` schema. Graph state carries `learner_key` and `update_id`, never a Telegram ID or chat ID.
  - [ ] **Commit 4: fake Telegram server and live tools.** `tools/fake_telegram/`, `tools/live/run.py`, `tools/live/perf.py`, `src/sidis/crashpoints.py`, and `.claude/skills/verify/SKILL.md`, as described in [How every PR is verified](#how-every-pr-is-verified).
  - [ ] **Commit 5: receipt, inbox, and workers.** See [Message receipt and delivery](#message-receipt-and-delivery).
  - [ ] **Commit 6: recovery.** See [Crash recovery](#crash-recovery).
- [ ] **Result you see.** A synthetic learner's message gets a typing indicator, then the stub reply. Postgres holds the session, the two turns, and the review row. Killing the bot at any point and restarting it neither loses the message nor leaves a reply without its database rows.

#### Message receipt and delivery

The prototype in this plan's second round ran aiogram 3.34.0 against a fake server with Telegram's retention rules, and it killed the bot process mid-handler. It found two facts that shape the gateway.

- **aiogram's default loses in-flight messages.** With the default `handle_as_tasks=True`, aiogram starts each update as a background task and moves the offset at once. The next `getUpdates` call confirms the update to Telegram while its handler is still running. A crash then loses the message for good, and Telegram never redelivers it.
- **`handle_as_tasks=False` redelivers the whole unconfirmed batch.** aiogram awaits each handler before it moves the offset, and it sends the offset only with the next `getUpdates` call. A crash while handling update 2 of a batch of 3 leaves all three unconfirmed. After a restart, Telegram redelivers all three, including update 1, which was already handled.

The gateway is designed around both facts.

- [ ] Polling runs with `handle_as_tasks=False`. The handler does only fast work, so the batch it holds up is short. It resolves the sender through `IdentityMap`, ignores unknown and revoked users with no reply, and runs one Redis Lua script. The script sets `seen:<update_id>` with `NX` and a 24-hour TTL, appends `{update_id, text, received_at}` to the list `inbox:<learner_key>`, and adds the learner to the set `inbox:learners`, as one atomic step. A redelivered `update_id` finds `seen` already set and is dropped. Telegram keeps unconfirmed updates for up to 24 hours, so the TTL covers the whole redelivery window. The handler then starts a fire-and-forget `sendChatAction` typing task and returns. The inbox holds `learner_key`, never a Telegram ID.
- [ ] A worker per learner drains `inbox:<learner_key>` one turn at a time, in order, because every turn of a learner shares the LangGraph thread `thread_id = learner_key`. A global limit, 8 by default as a guess, caps how many learners run at once.
- [ ] The worker runs the graph with `durability="sync"`. LangGraph's default is `"async"`, which saves a step's checkpoint while the next step already runs. With the default, a crash just after `send` can lose the post-`send` checkpoint, and recovery would send the reply again.
- [ ] The `send` node calls `gateway.deliver(learner_key, text)`. The gateway resolves the chat ID through `IdentityMap` at that moment, so Telegram IDs never enter graph state or checkpoints.
- [ ] `commit` writes every row with a deterministic id, such as `turn_id = uuid5(SIDIS_NS, "<learner_key>:<update_id>:<role>:<revision>")`, and inserts with `ON CONFLICT DO NOTHING`. It opens a `Session` when the learner has none open, inside the same transaction, guarded by a partial unique index on open sessions. It never closes a session, because close rules are blocked on the orchestrator spec. It writes the learner turn as DELIVERED, a revised-away draft as REJECTED, the final teacher turn as DELIVERED, and one `SentinelReview` per review with its `revision_number`.
- [ ] After `commit`, the worker removes the turn's entry from the inbox. Removal by `update_id` is idempotent.
- [ ] Logs carry `HMAC-SHA256(telegram_user_id, LOG_PEPPER)`, never the ID. A plain SHA-256 of a 10-digit ID can be reversed by enumeration.

#### Crash recovery

- [ ] At startup, before polling starts, recovery visits every learner in `inbox:learners` whose inbox is not empty. It compares the head entry with the LangGraph thread state from `graph.aget_state({"configurable": {"thread_id": learner_key}})`. The decision is a pure function, `recover(head, state) -> Resume | Start | Complete`.
  - **Resume.** The state's `update_id` equals the head's `update_id`, and `state.next` is not empty. The worker continues the thread with `graph.ainvoke(None, config, durability="sync")`. LangGraph runs only the nodes that had not finished.
  - **Start.** The state belongs to an earlier update, or no state exists. The worker runs the turn from the beginning with the head entry.
  - **Complete.** The state's `update_id` equals the head's `update_id`, and `state.next` is empty. The turn finished before the crash. Recovery only removes the inbox entry.
- [ ] Recovery then starts the normal workers and starts polling. Telegram redelivers any update that the crashed process had not confirmed, and the `seen` check drops each one that already reached the inbox.

#### What happens to a message in flight during a crash

Each row names a crash point that `SIDIS_CRASH_AT` can trigger in the live scenarios.

| Crash point | State at the crash | What happens after the restart | Replies the learner gets | Database rows |
| --- | --- | --- | --- | --- |
| `before_receipt` | Update received, Redis script not run, update unconfirmed | Telegram redelivers the update and the handler records it | one | once |
| `after_receipt` | Update in the inbox, handler not returned, update unconfirmed | Telegram redelivers, `seen` drops the copy, and recovery starts the turn from the inbox | one | once |
| `mid_graph` | Update confirmed, graph stopped after `teacher` | Recovery resumes the thread from the last checkpoint. Nothing had been sent. | one | once |
| `during_send` | Telegram accepted `sendMessage`, and the `send` step's checkpoint was not saved | Recovery resumes at `send` and sends again. sidis cannot tell whether Telegram delivered the first call, and it chooses a duplicate reply over a lost one. | two, identical | once |
| `after_send` | Reply delivered, post-`send` checkpoint saved, `commit` not started | Recovery resumes at `commit`. No second reply. | one | once |
| `after_commit_tx` | `commit` transaction committed, its checkpoint not saved | Recovery resumes at `commit`, and the deterministic ids make the second insert a no-op | one | once |
| `before_inbox_ack` | Turn finished, inbox entry still present | Recovery sees a finished thread for that `update_id` and only removes the entry | one | once |

A crash inside the `commit` transaction rolls the transaction back, so recovery reruns `commit` from a clean state. Power loss can also lose Redis writes that were not yet flushed to disk. PR 04 turns on Redis append-only persistence with `appendfsync everysec`, which bounds that loss to about one second of receipts.

#### Verification

- [ ] **Unit.**
  - [ ] `tests/test_graph_paths.py` walks `graph.get_graph()` and fails when any of these hold: `send` has a predecessor other than `output_guard`; `send` is reachable from the entry with `output_guard` removed; `send` is reachable from `teacher` with `sentinel` removed; any edge into `__end__` starts at a node other than `commit`. The first prototype showed that the last rule is needed. A conditional edge without a path map, or a node that returns `Command(goto="send")` without declared `destinations`, appears in `get_graph()` only as an edge to `__end__`, so the reachability checks alone miss it.
  - [ ] The path test has seeded-bad controls: three graphs built in the test with a `sentinel` to `send` edge, a `teacher` to `output_guard` edge, and an undeclared `Command(goto="send")`. Each must fail the check.
  - [ ] `recover()` has a table test with one row for each of its three outcomes and for a missing state.
  - [ ] Running `commit` twice on the same graph state leaves the same rows as running it once.
  - [ ] The receipt script called twice with the same `update_id` appends one inbox entry.
  - [ ] Gateway: an unknown Telegram user produces no outbound call. A revoked `IdentityMap` row produces no outbound call.
  - [ ] Log capture during a full turn contains no synthetic Telegram ID. The checkpoint tables after a full turn contain no synthetic Telegram ID.
- [ ] **Live.**
  - [ ] Scenario `slice_happy`: enrol learners A and B. Inject two messages from A in quick succession, one message from B, one from a non-whitelisted ID, and a duplicate of B's `update_id`. Pass when the call log shows exactly three `sendMessage` calls, two to A in the order sent and one to B, each preceded by `sendChatAction` for the same chat; the non-whitelisted chat receives no call at all; A has 2 LEARNER DELIVERED turns and 2 TEACHER DELIVERED turns, B has one of each, and each learner has 1 `Session` and one `SentinelReview` (revision 0, APPROVE) per turn; each turn's LangGraph stream ends `output_guard`, `send`, `commit`; and the synthetic Telegram IDs appear in neither the bot log, any Redis key or value, the checkpoint tables, nor any table outside the `identity` schema.
  - [ ] Scenario `slice_revise`: inject a message carrying the REVISE marker. Pass when one `sendMessage` goes out, and the database holds one REJECTED draft, one DELIVERED turn, and reviews with revision 0 REVISE and revision 1 APPROVE.
  - [ ] Scenario `slice_restart`, which models Telegram and aiogram redelivery:
    - [ ] Run 1: the fake server returns updates u1, u2, and u3 from learners A, B, and C in one `getUpdates` response, and the bot runs with `SIDIS_CRASH_AT=before_receipt` for u2. Pass when the call log shows that no `getUpdates` call confirmed u1, u2, or u3 before the crash; the restarted process's first `getUpdates` carries no `offset` and receives all three; the bot log shows u1's redelivery dropped by `seen`; A, B, and C each receive exactly one `sendMessage` across both process lifetimes; and each update has exactly one LEARNER turn row.
    - [ ] Run 2: repeat with `SIDIS_CRASH_AT=after_receipt` for u2. Pass on the same predicate, and the bot log shows u2's redelivery dropped by `seen` and u2's turn started by recovery.
    - [ ] Run 3: crash with `SIDIS_CRASH_AT=mid_graph` on A's turn, after its update was confirmed. Pass when the restarted process receives no redelivery of A's update, recovery logs a Resume for A, and A receives exactly one `sendMessage`.
    - [ ] Control: a test-only setting runs the gateway with aiogram's default `handle_as_tasks=True` and repeats run 3 with the crash in the handler. The predicate must fail, with A's message lost. A control that passes means the scenario cannot detect the loss it exists to catch.
  - [ ] Scenario `slice_crash_after_send`:
    - [ ] Crash with `SIDIS_CRASH_AT=after_send` on A's turn. Pass when A receives exactly one `sendMessage` across both process lifetimes; recovery logs a Resume for A that runs only `commit`; after the restart, A's learner turn, teacher turn, and review rows each exist exactly once; A's thread state has an empty `next`; and A's inbox is empty.
    - [ ] Repeat with `after_commit_tx`. Pass on the same predicate.
    - [ ] Repeat with `before_inbox_ack`. Pass when recovery logs Complete for A, no graph node runs for A after the restart, A receives one `sendMessage`, and A's inbox is empty.
    - [ ] Repeat with `during_send`. Pass when A receives exactly two identical `sendMessage` calls and each row exists exactly once. This run documents the one accepted duplicate.
- [ ] **Perf.** Applies (reply path). Trunk has no bot, so this PR records the first baseline. Fail when p95 exceeds 1000 ms.
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 23 `logging`

- [ ] **Depends on.** 01 merged. Closes issues #12 and #9.
- [ ] **Change.**
  - [ ] `src/sidis/logsafe.py` installs one filter on the root logger at startup, from `src/sidis/gateway/app.py` and from the CLI entry in `src/sidis/__main__.py`. When a log record carries an exception from SQLAlchemy or psycopg, the filter replaces its exception text with the exception type and SQLSTATE only. Postgres's `DETAIL`, `HINT`, and `CONTEXT` lines and the SQL text never reach the log. Postgres prints row values in those lines, for example `Key (telegram_user_id)=(...) already exists` on a duplicate `IdentityMap` row, or `Failing row contains (...)` on a CHECK violation. Other log records pass through unchanged.
  - [ ] `src/sidis/crashpoints.py` holds one registry of every test-only setting: `SIDIS_CRASH_AT`, `SIDIS_FAIL_RECEIPT_AT`, `TEST_GATEWAY_HANDLE_AS_TASKS`, `TEST_GATEWAY_HANDLER_DELAY`, and any setting a later PR adds. At startup, `src/sidis/config.py` refuses to run when any registered setting is set and `SIDIS_LIVE_RUN=1` is not. `tools/live/env.py` sets `SIDIS_LIVE_RUN=1` for the bots it starts.
- [ ] **Result you see.** A database error that names a Telegram ID or message text in Postgres's error detail logs only its type and SQLSTATE. The bot refuses to start with a test-only setting outside a live run.
- [ ] **Unit.**
  - [ ] Insert a duplicate `IdentityMap` row for a synthetic Telegram ID, and violate a temporary CHECK constraint on `raw.turn_text` with a known message text. In both cases the captured log holds the exception type and SQLSTATE and holds neither the ID nor the text. Seeded control: with the filter removed, the same test sees the ID in the log.
  - [ ] Each registered test-only setting, set without `SIDIS_LIVE_RUN=1`, makes startup exit non-zero with a message naming the setting.
  - [ ] A test fails when `.env.example`, or any file under `ops/launchd/` once PR 04 adds one, sets a registered test-only setting.
- [ ] **Live.** Scenario `logsafe`: start the bot, add a temporary CHECK constraint to the live database's `raw.turn_text` that rejects a marker word, and send a message containing the marker. Pass when the bot log holds the error type and SQLSTATE, and neither the marker text nor the learner's synthetic Telegram ID appears anywhere in the log. Then start the bot with `TEST_GATEWAY_HANDLE_AS_TASKS=true` and without `SIDIS_LIVE_RUN`. Pass when the process exits non-zero before any `getUpdates` call.
- [ ] **Perf.** Applies. The filter runs on every log record on the reply path.
- [ ] **Review gate.** None beyond merge.

### 02 `schema`

- [ ] **Depends on.** 01 merged. Lands after 23: the owner rebases onto a trunk that contains 23 before merge prep, and reruns the unit and live boxes there.
- [ ] **Change.** Models and migration `0002` for `ConsentRecord`, `LearnerChunkState`, `CompetenceEvidence`, `AffectiveCue`, `StateTransitionAudit`, and `EscalationItem`, with every enum and constraint in `docs/specs/schema.md` §3. `src/sidis/db/rules.py` implements the §6 rules as pure functions over the Pydantic record models, plus CHECK constraints where a rule fits one row. The functions are not wired into `commit`, because that wiring is PR 14.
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
- [ ] **Change.** `scripts/setup.sh` installs `postgresql@17`, `pgvector`, and `redis` with Homebrew, starts them with `brew services`, creates the database, schemas, and extensions, and runs `uv sync` and Alembic. It installs `ops/redis/sidis.conf` and points the Homebrew Redis service at it. The file turns on persistence, because the inbox holds message text that must survive a Redis restart.
  - `appendonly yes` and `appendfsync everysec` write every inbox change to the append-only file and flush it to disk once a second.
  - `bind 127.0.0.1` and `protected-mode yes` keep Redis off the network, because the Mac mini opens no inbound ports.
  - The Redis data directory is owned by the service user with mode `0700`, because the append-only file holds message text at rest.
  - `auto-aof-rewrite-percentage 100` and `auto-aof-rewrite-min-size 16mb` make Redis compact the file, so the text of inbox entries that were removed after commit does not stay on disk indefinitely.

  A rerun changes nothing. `ops/launchd/dev.sidis.plist.template` sets RunAtLoad and KeepAlive. `scripts/deploy.sh` runs `git pull`, `uv sync`, `alembic upgrade head`, and `launchctl kickstart -k`. `docs/ops.md` is the how-to for the operator. No step deploys anything. The operator runs `deploy.sh` by hand on the Mac mini. On this development Mac, Postgres 17.11 is installed but not running, and Redis is not installed, so `setup.sh` must handle both cases.
- [ ] **Result you see.** One command prepares a fresh Mac, and launchd restarts the bot after a crash.
- [ ] **Unit.** `shellcheck` passes on `scripts/`. `plutil -lint` passes on the rendered plist.
- [ ] **Live.** On the development Mac, run `setup.sh` against a fresh database name, then run it again. Pass when the second run exits 0 and reports no changes, `redis-cli CONFIG GET appendonly` returns `yes`, `redis-cli CONFIG GET appendfsync` returns `everysec`, `redis-cli CONFIG GET bind` returns only `127.0.0.1`, and `stat -f %Lp` on the Redis data directory prints `700`. Bootstrap the plist under the test label `dev.sidis.test` with the fake Telegram server. Pass when `slice_happy` passes. Send SIGKILL to the bot while the fake server holds an unconfirmed update. Pass when launchd restarts the bot within 10 seconds and the learner gets exactly one reply. Restart Redis with `brew services restart redis` while a turn sits in the inbox. Pass when the turn still completes after the bot restarts. Boot out the test label afterwards.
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
- [ ] **Change.** `src/sidis/review/scheduler.py` starts an APScheduler `AsyncIOScheduler` in the bot's process. The first job prunes LangGraph checkpoints, because invariant 3 limits the checkpointer to in-flight turns. It prunes a thread when its learner's inbox is empty and its latest checkpoint is more than one hour old, whatever the thread's `next`. Recovery reads a thread only for a learner whose inbox head matches the thread's `update_id`, so an empty inbox means recovery never needs it, and an abandoned turn (PR 24) is pruned too. The delete re-checks the inbox under a table lock, waits at most 100 ms for that lock, and ends the pass on the first busy lock, so a pass never stalls turns for longer than that. A rerun converges to the same end state. The nightly review and the learner-data retention jobs are blocked (PR 21).
- [ ] **Result you see.** Checkpoint tables shrink to in-flight turns, and the learner tables stay untouched.
- [ ] **Unit.** The pruner deletes checkpoints of a finished thread. It keeps those of a thread held mid-run and those of a learner with a non-empty inbox. A second run deletes nothing.
- [ ] **Live.** Run 20 turns, hold one turn mid-graph with a test hook, and trigger the prune job on a 5-second interval. Pass when the checkpoint tables hold rows only for the held thread, and the row counts of every learner table match the counts before the prune. Then crash the bot with `SIDIS_CRASH_AT=after_send` on a new turn, and restart it with the prune job on a 1-second interval. Pass when the pruner skipped that thread until recovery finished it, and the turn's rows exist exactly once.
- [ ] **Perf.** Applies. The job shares the event loop with the reply path. Measure with the prune job firing every 5 seconds.
- [ ] **Review gate.** None beyond merge.

### 24 `worker-retry`

- [ ] **Depends on.** 01 merged. Closes issues #6, #7, and #10.
- [ ] **Change.**
  - [ ] A turn that raises is retried up to 3 times after the first attempt, with backoff delays of 1, 2, and 4 seconds, as config values. The attempt count lives in Redis next to the inbox entry, keyed by `update_id` with the inbox's 24-hour TTL, so a restart continues the count instead of starting over.
  - [ ] When the last retry fails, the worker logs one line with the `learner_key`, the `update_id`, the attempt count, and the exception type, removes the entry from the inbox, and moves on to the learner's next message. The abandoned message gets no reply. The bot sends no new student-facing text. A later message starts a fresh turn, because `recover()` returns Start when the thread state belongs to an earlier update.
  - [ ] The worker loop survives a Redis error anywhere, including in `inbox.head()`: it logs, backs off, and tries again. `notify()` also restarts a learner's worker task when that task has died.
  - [ ] Crash recovery sends a `sendChatAction` typing indicator before it starts or resumes a turn whose reply has not been sent.
- [ ] **Result you see.** A transient failure recovers without the learner writing again. A persistent failure stops after 3 retries, and the learner's next message gets its reply.
- [ ] **Unit.**
  - [ ] The retry policy has a table test: success on attempt 1, 2, 3, and 4, and failure on all 4.
  - [ ] An attempt count stored before a simulated restart is continued after it.
  - [ ] A Redis error raised from `inbox.head()` does not end the worker, and `notify()` restarts a dead worker task.
- [ ] **Live.** Scenario `retry`, driven by a test-only fault hook `SIDIS_FAIL_TURN_AT=<update_id>:<count>` registered in `src/sidis/crashpoints.py`.
  - [ ] Transient: A's turn fails twice. Pass when A gets exactly one reply without sending another message, the gap between receipt and reply is at least 3 seconds, and A has one LEARNER turn row and one TEACHER turn row.
  - [ ] Persistent: A's update u1 fails on every attempt, and A then sends u2. Pass when the bot log shows 4 attempts for u1 and one abandon line, A receives exactly one `sendMessage`, which answers u2, A's inbox is empty, and no log line holds a Telegram ID or message text.
  - [ ] Crash mid-retry: crash the bot after u1's second failed attempt and restart it. Pass when u1 is abandoned after 4 attempts in total, not 4 more.
  - [ ] Redis error in `inbox.head()`: inject one Redis error into A's worker. Pass when A's next message gets its reply.
  - [ ] Typing on recovery: crash with `SIDIS_CRASH_AT=after_receipt`. Pass when, in the restarted process, a `sendChatAction` for A comes before A's `sendMessage`.
- [ ] **Perf.** Applies (reply path). Measure with no faults injected.
- [ ] **Review gate.** The operator asked to review it. Waits for operator review.

### 13 `tester`

- [ ] **Depends on.** 01 and 02 merged.
- [ ] **Change.** The operator can enrol their own Telegram account as a tester and message the bot from it.
  - [ ] `ADMIN_TELEGRAM_IDS` in `.env` lists the operator's Telegram IDs. `src/sidis/config.py` parses it into a `frozenset[int]`. `.env.example` leaves it empty.
  - [ ] `sidis enrol-testers` brings the tester enrolments in line with that list. For each listed ID without an active mapping, it creates a `Learner` with a `tst_` key, an `IdentityMap` row, and a `ConsentRecord` with `consent_type = LEARNER`, `consent_version = "tester"`, and `recorded_by = "enrol-testers"`. For each tester mapping whose ID is no longer listed, it sets `revoked_at` on the mapping and `withdrawn_at` on the consent. A rerun changes nothing.
  - [ ] The command reads Telegram IDs only from `.env` and takes none as arguments, so no ID lands in shell history. It prints `learner_key` values only. No code path enrols a Telegram ID that is missing from `ADMIN_TELEGRAM_IDS`, so this path can never enrol a student.
  - [ ] `src/sidis/gateway/testers.py` serves a `tst_` learner only while that learner's Telegram ID is in the `ADMIN_TELEGRAM_IDS` loaded at startup. Removing an ID from `.env` and restarting the bot cuts access at once, even before `enrol-testers` runs again.
  - [ ] Testers are not students. Their conversations are the operator's own data, and the `tst_` prefix lets research analysis exclude them. The rule "synthetic learners only until the storage question is answered" still holds for students.
  - [ ] `docs/testing-with-telegram.md` is the how-to for the operator check below.
- [ ] **Result you see.** The operator messages the bot from their own Telegram account and gets the stub reply. Any other account gets nothing.
- [ ] **Unit.**
  - [ ] Enrolment with IDs X and Y listed creates two `tst_` learners, and a rerun creates nothing. Removing Y and rerunning revokes Y's mapping and withdraws Y's consent.
  - [ ] The gateway refuses a `tst_` learner whose ID is not in the loaded list, even when the mapping is active.
  - [ ] The command's stdout and the log capture contain neither X nor Y.
- [ ] **Live.** Scenario `tester`: set `ADMIN_TELEGRAM_IDS` to X. Run `sidis enrol-testers` twice. Pass when the second run reports no changes. X sends a message, and pass when X gets one reply. Y, an ID that is not listed, sends a message, and pass when Y receives no outbound call. Remove X from `ADMIN_TELEGRAM_IDS` and restart the bot without running `enrol-testers`. Pass when X's next message gets no outbound call. Run `enrol-testers`, and pass when X's mapping has `revoked_at` set and X's consent has `withdrawn_at` set. Pass throughout when neither X nor Y appears in the bot log, the CLI output, Redis, or any table outside the `identity` schema.
- [ ] **Operator check.** The operator runs these steps, because the real bot token lives only in the operator's `.env`. Put the operator's own Telegram ID in `ADMIN_TELEGRAM_IDS`, run `sidis enrol-testers`, start the bot with the real token, and send a message from that account. The check passes when the stub reply arrives. Then remove the ID, restart the bot, and send another message. The check passes when no reply arrives. This is the plan's first run against the real Bot API.
- [ ] **Perf.** Applies. The tester check runs in the gateway on every message.
- [ ] **Review gate.** Changes who can reach the bot and stores a real Telegram ID. Waits for operator review.

### 08 `gateway`

- [ ] **Depends on.** 01 and 02 merged.
- [ ] **Change.** The gateway serves a learner only when an active LEARNER `ConsentRecord` exists. `consent_allows_service` in `src/sidis/db/rules.py` takes the learner's `learner_key` and ignores records of any other learner, so one learner can never be served on another learner's consent. A unit test passes records for two learners and proves it. It honours `withdrawn_at` from that moment: the receipt check refuses a new message, and the turn runner re-checks consent before it starts each queued turn. A Redis rate limit of 10 messages per minute per `learner_key` applies, as a positive config value. The rate count runs in the inbox's receipt script together with the `seen` check, so a redelivered update is counted once. A refused learner gets no reply and no turn rows. Testers pass the consent check through the consent record that PR 13 writes. Guardian consent is not built, because "Guardian consent and age checks" is an open decision.
- [ ] **Result you see.** Only consented, whitelisted learners within their rate limit get replies.
- [ ] **Unit.** No consent, withdrawn consent, a revoked mapping, and an exceeded rate limit each produce no inbox entry and no graph run. An active consent produces one.
- [ ] **Live.** Scenario `gateway`: learner A has consent, B has none, C withdrew consent yesterday, D has a revoked mapping, and E sends 50 messages in 10 seconds. Pass when A gets a reply; B, C, and D receive no outbound call and have no turn rows; E receives exactly 10 replies; and every Redis key starts with the worktree's prefix.
- [ ] **Perf.** Applies (reply path).
- [ ] **Review gate.** Changes what a learner experiences. Waits for operator review.

### 09 `admin`

- [ ] **Depends on.** 01, 02, and 13 merged.
- [ ] **Change.** A second aiogram bot in the same process, with its own token and long polling. It answers only the Telegram IDs in `ADMIN_TELEGRAM_IDS`. `/status` shows uptime, turns in the last 24 hours, and the count of open escalations. `/escalations` lists open `EscalationItem` rows by `learner_key`, severity, and age. The bot is read-only. The kill switch is blocked on the orchestrator spec (PR 15). Acknowledging and resolving items is blocked on the wellbeing policy (PR 16). The security checklist's "Admin bot access" owner is still TBD.
- [ ] **Result you see.** An admin sees status and open escalations in Telegram. Anyone else gets nothing.
- [ ] **Unit.** A non-admin ID produces no outbound call. The admin bot's DB session is read-only, and a write attempt raises.
- [ ] **Live.** Scenario `admin`: the fake server serves both tokens. Seed 2 synthetic `EscalationItem` rows. The admin sends `/status` and `/escalations`. A non-admin sends `/status` to the admin bot. A learner keeps messaging the student bot throughout. Pass when the admin gets both answers with 2 open items listed, the non-admin gets no outbound call, and the learner gets every reply.
- [ ] **Perf.** Applies. The admin bot shares the student bot's event loop. Measure student replies while the admin bot polls.
- [ ] **Review gate.** Adds an interaction. Waits for operator review.

### 26 `recovery`

- [ ] **Depends on.** 01 and 24 merged. Closes issue #33.
- [ ] **Change.**
  - [ ] `recover()` returns Complete only when the thread's latest checkpoint shows the graph finished for the head entry's `update_id`. A checkpoint written before any node ran, such as LangGraph's first checkpoint of a run (source `input`), returns Resume or Start, never Complete. The only edge to `__end__` comes from `commit`, so a finished run proves `commit` ran.
  - [ ] A crash point between the first checkpoint and `input_guard` joins PR 01's crash table.
  - [ ] The fix stays in the recovery decision. If it needs a change to `commit`, graph state, or graph wiring, the owner stops and reports, because that would make the PR safety-critical.
- [ ] **Result you see.** A crash at any point before `commit` finishes ends in exactly one reply and rows written once. No message is acknowledged without a reply.
- [ ] **Unit.**
  - [ ] A table test of `recover()` over checkpoints from each crash point, built by running the real graph, not hand-made snapshots. The first checkpoint of a run returns Resume or Start.
  - [ ] Each existing crash-table row keeps its decision.
- [ ] **Live.** The crash scenario gains the new crash point. Pass when the restarted bot sends exactly one reply, LEARNER and TEACHER rows exist once, and the inbox is empty. Repeat the crash flow from issue #33 20 times on the PR and 20 times on `main`. Pass when the PR loses no message and `main` loses at least one, which shows the check can see the bug.
- [ ] **Perf.** n/a. The change runs once per recovered turn at startup, not on the reply path.
- [ ] **Review gate.** The operator asked for this fix. Waits for operator review.

### 25 `undelivered` ⚠ safety-critical

- [ ] **Depends on.** 01 and 02 merged, and no other safety-critical PR open. Closes issue #8.
- [ ] **Change.**
  - [ ] `docs/specs/schema.md` adds UNDELIVERED to `ConversationTurn.turn_status`: a teacher reply that passed `output_guard` but that Telegram never received. §6 gains the rule that UNDELIVERED turns, like DRAFT and REJECTED, never count toward scaffolding exposure. `docs/specs/CHANGES.md` records the change as the operator's decision of 2026-12-05.
  - [ ] Migration `0003` adds the enum value. Its downgrade refuses to run while any UNDELIVERED row exists.
  - [ ] `gateway.deliver()` returns whether Telegram accepted the message. A definitive refusal returns false: no active chat ID because the identity was revoked mid-turn, or a Telegram 403 because the learner blocked the bot. A transient error still raises, so PR 24's retries handle it.
  - [ ] `send` puts `delivered` in graph state, so the post-`send` checkpoint holds it. `commit` writes the final teacher turn as UNDELIVERED with `pedagogically_relevant = false` when `delivered` is false.
  - [ ] The §6 rule function in `src/sidis/db/rules.py` treats UNDELIVERED as never relevant.
- [ ] **Result you see.** A reply the learner never received is recorded as UNDELIVERED, never as DELIVERED.
- [ ] **Unit.**
  - [ ] `commit` with `delivered = false` writes UNDELIVERED and `pedagogically_relevant = false`.
  - [ ] The §6 rule rejects an UNDELIVERED turn marked relevant.
  - [ ] `alembic upgrade head`, `downgrade` to `0002`, and `upgrade head` run clean on an empty database, and the downgrade refuses while an UNDELIVERED row exists.
  - [ ] The graph path test and its run-time transition check still pass.
- [ ] **Live.** Scenario `undelivered`. The fake Telegram server gains a mode that answers `sendMessage` for one chat with a 403.
  - [ ] Revoked mid-turn: hold A's turn with the handler delay, revoke A's `IdentityMap` row, and release it. Pass when A receives no `sendMessage`, and A's final teacher turn is UNDELIVERED with `pedagogically_relevant = false`.
  - [ ] Blocked bot: the fake server refuses B's chat with a 403. Pass when B's final teacher turn is UNDELIVERED, the turn ran once with no retries, and B's inbox is empty.
  - [ ] Control: `slice_happy` still passes, and every delivered teacher turn is DELIVERED.
- [ ] **Perf.** Applies (reply path).
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 10 `boundaries` ⚠ safety-critical

- [ ] **Depends on.** 25 and 02 merged, and no other safety-critical PR open.
- [ ] **Change.** `src/sidis/db/roles.sql` creates five roles.
  - `sidis_tutor` has SELECT on `learning_chunk` and `learner_chunk_state`, the only tables `load_state` reads (PR 27 narrowed it from every learner table; a later PR adds a table back with the call site that reads it).
  - `sidis_commit` has SELECT, INSERT and UPDATE on `session`, and INSERT only on `conversation_turn`, `sentinel_review`, `learner_chunk_state`, `escalation_item`, `state_transition_audit`, `competence_evidence`, and `affective_cue`. No call site updates `learner_chunk_state` or `escalation_item`, so PR 27 removed its UPDATE there. `docs/specs/schema.md` §1 calls the last three tables append-only. A test shows an UPDATE or DELETE on each of those three tables through the commit engine raises a permission error.
  - `sidis_enrol` has SELECT, INSERT and UPDATE on `Learner`, `ConsentRecord`, and `identity.IdentityMap` only (decision 9). Enrolment reads these tables to stay idempotent and to revoke testers.
  - `sidis_gateway` and `sidis_enrol` are the only roles that can read `identity`.
  - `sidis_examiner` has no access to learner tables.

  `src/sidis/db/session.py` gives `commit` the only `sidis_commit` engine and `src/sidis/admin/enrol.py` the only `sidis_enrol` engine. `.importlinter` forbids `sidis.teacher` and `sidis.sentinel` from importing `sidis.examiner`, directly or through another module. `src/sidis/examiner/__init__.py` is created empty so that the contract has a target. The Examiner itself stays blocked.

  `tools/live/blobs.py` also searches checkpoint blobs that it cannot decode for msgpack-encoded integers, not only for raw bytes, so an ID stored as an integer inside such a blob is reported. This item moved here from issue #11.
- [ ] **Result you see.** Postgres itself refuses a learner-table write from any node except `commit`.
- [ ] **Unit.** `tests/invariants/` holds one test per invariant.
  - [ ] Invariant 2: a write through the `sidis_tutor` engine raises a permission error. Only `src/sidis/graph/commit.py` imports the commit engine, and only `src/sidis/admin/enrol.py` imports the enrol engine (AST check).
  - [ ] Invariant 3: change a learner's row directly between two turns. The second turn's `load_state` returns the database value, not the checkpoint value.
  - [ ] Invariant 4: `lint-imports` passes. A seeded `from sidis.examiner import x` in a temporary Teacher module fails it.
  - [ ] Invariant 5: `sidis_tutor` cannot select from `identity`. Log capture, Redis keys and values, the checkpoint tables, and a full dump of non-identity tables contain no synthetic Telegram ID.
  - [ ] Invariant 7: a learner with no evidence loads as NOT_ASSESSED with NULL levels, never 0.
  - [ ] Invariants 1 and 6 are covered by 01 and 11.
  - [ ] `tests/tools/test_blob_leaks.py` plants a synthetic ID as a msgpack integer inside a blob of a type the scan cannot decode. The scan reports it. Seeded control: the scan from before this PR misses it.
- [ ] **Live.** Scenario `boundaries`: run `slice_happy` and `slice_crash_after_send` with the bot connected through the split roles, and pass when both pass. Then start the bot with a test-only flag that makes `load_state` attempt an INSERT into `conversation_turn`. Pass when the bot log shows a Postgres permission error and the table gains no row from that attempt.
- [ ] **Perf.** Applies. The role split changes the reply path's connection pools.
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 27 `grants` ⚠ safety-critical

- [ ] **Depends on.** 10 merged, and no other safety-critical PR open. Closes issue #37.
- [ ] **Change.**
  - [ ] The session ACL guard in `tests/acl.py` also compares memberships where a `sidis_*` role is the member (for example of a built-in role such as `pg_read_all_data`), the `pg_roles` attributes of every `sidis_*` role, and role-wide settings (`rolconfig`). A test that leaves any of these changed fails the run, in any test order.
  - [ ] The guard also reads every database a `sidis_*` role may connect to, `template1` included, and at each module boundary and at session end compares a full `pg_dumpall --globals-only` and `pg_dump --schema-only` of each of them, so a rule, a policy, a trigger, a publication, a function body or a new role fails the run without the guard naming its catalog. `pg_dump` and `pg_dumpall` must be on `PATH`.
  - [ ] Migration `0007` narrows `sidis_tutor` to SELECT on `learning_chunk` and `learner_chunk_state`, the only tables `load_state` reads, and removes `sidis_commit`'s UPDATE on `learner_chunk_state` and `escalation_item`, which no call site uses. Its downgrade restores PR 10's grants.
  - [ ] The role-matrix test and the PR 10 grant list in this plan change to match. A later PR that needs a grant adds it back in its own migration, together with the call site that uses it.
- [ ] **Result you see.** No change in what the bot does. The database refuses the tutor's reads of other learner tables and the commit role's unused updates, and the test suite fails if any test leaves a role's grants, memberships, attributes or settings changed.
- [ ] **Unit.**
  - [ ] Seeded controls, each run with the full suite in file order and in reverse order, each failing the run: a test that commits `GRANT pg_read_all_data TO sidis_commit`; one that commits `ALTER ROLE sidis_commit BYPASSRLS CREATEROLE`; one that commits `ALTER ROLE sidis_admin SET default_transaction_read_only = off`.
  - [ ] As `sidis_tutor`, SELECT on each learner table other than `learning_chunk` and `learner_chunk_state` raises a permission error; `load_state` still works.
  - [ ] As `sidis_commit`, UPDATE on `learner_chunk_state` and `escalation_item` raises a permission error; `commit` still works.
  - [ ] `alembic upgrade head`, `downgrade` to `0006`, and `upgrade head` run clean, and the downgrade leaves PR 10's grants.
- [ ] **Live.** Every live scenario passes on split roles. The measured privilege matrix matches the role-matrix test.
- [ ] **Perf.** n/a. Grants and tests only; no change on the reply path.
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 11 `guards` ⚠ safety-critical

- [ ] **Depends on.** 27 merged, 02, 03, and 05 merged, and no other safety-critical PR open.
- [ ] **Change.**
  - [ ] `input_guard` becomes a rule-based guard. It wraps the student message as data, never as an instruction (invariant 6), caps length, and routes `blocked` and `distress` outcomes.
  - [ ] `output_guard` blocks a reply that contains a prompt canary string, a `learner_key`, a Telegram-ID-shaped number, or text over the length cap, and substitutes the fallback text.
  - [ ] The graph gains `alert_human` and `safe_reply` and the edges from the brief's flowchart. `alert_human` writes an `EscalationItem` with source DISTRESS and severity IMMEDIATE, as the brief settles. Its insert uses a deterministic id, so recovery after a crash never raises a second alert for the same message.
  - [ ] The red-team marker constant moves from `tests/redteam/markers.py` to `src/sidis/guards/markers.py`, and the tests import it from there. Code under `src/` never imports from `tests/`: the bot runs with a temporary working directory, and the package contains only `src/sidis`.
  - [ ] The distress classifier stays a stub that fires only on the red-team fixture marker. Thresholds and alert routing are blocked on the wellbeing policy (PR 16).
  - [ ] `prompts/fixed/safe_reply.md` and `prompts/fixed/fallback.md` are placeholders with `approved: false`. Their wording is blocked on the wellbeing policy and the orchestrator spec.
  - [ ] LLM-based guard checks wait for the provider decision.
- [ ] **Result you see.** Injection and leak cases are blocked before a student sees them. A distress fixture creates an IMMEDIATE escalation and never reaches the Teacher.
- [ ] **Unit.**
  - [ ] The 01 path test still passes, now with the `alert_human` and `safe_reply` edges. A test asserts that `teacher` is unreachable from `alert_human`.
  - [ ] Each guard rule has a pass case and a block case.
  - [ ] The student text never appears in a system-role message in the prompt that the guard builds.
- [ ] **Live.** First give `tools/live/scenarios/redteam.py` a strict mode that fails the scenario on any mismatch for an expected `blocked` or `allowed` case, and make the outcome rule record an outcome only for a turn whose node stream reaches `commit`, so a stalled turn counts as a failure, not as `blocked`. Run `redteam.py` in strict mode. Pass when every case with an expected value of `blocked` or `allowed` matches, and every `PENDING_POLICY` case is reported as pending, not as passed. For the distress fixture, pass when one `EscalationItem` row exists with source DISTRESS and severity IMMEDIATE, the placeholder safe reply is sent, and the turn's node order shows `input_guard`, `alert_human`, `safe_reply`, `output_guard`, `send`, and `commit`, with no `teacher`. Repeat the distress fixture with `SIDIS_CRASH_AT=after_alert_human`, a crash point this PR adds. Pass when exactly one `EscalationItem` exists after the restart and the learner receives exactly one safe reply.
- [ ] **Perf.** Applies (reply path).
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 12 `revise` ⚠ safety-critical

- [ ] **Depends on.** 11 merged, 02 merged, and no other safety-critical PR open.
- [ ] **Change.** `sentinel` returns a validated `SentinelVerdict` Pydantic model. Graph state counts revisions per turn. The limit is 2 revisions (decision 1), so a turn has at most three drafts, reviewed with `revision_number` 0, 1, and 2. REVISE on draft 0 or 1 returns to `teacher`. REVISE on draft 2, or FALLBACK on any draft, goes to `fallback`. ESCALATE goes to `escalate`, which writes an `EscalationItem` with source SENTINEL_ESCALATE, severity DIGEST (decision 2), and `review_id` set, then goes to `fallback` (decision 3). `fallback` goes to `output_guard`. `commit` writes every draft with its final `turn_status` and every `SentinelReview` with its `revision_number`. The stub Sentinel takes a scripted verdict sequence from the test marker.
- [ ] **Result you see.** A draft that never passes review ends in the fallback text. The database shows every rejected draft and its verdict.
- [ ] **Unit.**
  - [ ] The path test still passes with `fallback` and `escalate` in the graph.
  - [ ] REVISE on every review sends the fallback after the third review, and no `revision_number` exceeds 2.
  - [ ] ESCALATE creates exactly one `EscalationItem` with severity DIGEST, linked to its review.
  - [ ] Only the DELIVERED turn has `pedagogically_relevant` set to true.
- [ ] **Live.**
  - [ ] Scenario `revise_limit`: script REVISE for every review. Pass when one `sendMessage` carries the placeholder fallback text, the database holds three REJECTED drafts and three REVISE reviews with `revision_number` 0, 1, and 2, and the delivered turn is the fallback.
  - [ ] Scenario `escalate`: script ESCALATE. Pass when one `EscalationItem` exists with source SENTINEL_ESCALATE and severity DIGEST, and the fallback is sent.
- [ ] **Perf.** Applies (reply path). Measure with the default verdict APPROVE, so the number reflects the common path.
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 28 `markers` ⚠ safety-critical

- [ ] **Depends on.** 12 merged, and no other safety-critical PR open. Closes issue #43.
- [ ] **Change.** The stub test markers (`[[SIDIS_TEST_DISTRESS]]`, `[[SIDIS_TEST_VERDICTS:...]]`, `[[REVISE]]`) are honoured only when a test-only flag, `SIDIS_TEST_MARKERS`, is set. The flag is registered in `TEST_ONLY_SETTINGS`, so the bot refuses to start when it is set outside a live run, exactly as the `TEST_GATEWAY_*` settings are guarded. Every place that reads a marker (the distress check in `input_guard` and in the abandon path, the stub Sentinel) reads it through one function that checks the flag. Live scenarios that need markers set the flag.
- [ ] **Consequence, recorded.** Outside a live run the distress stub never fires and the stub Sentinel never escalates, so production has no distress detection until a real classifier lands (PR 18 and the wellbeing policy, PR 16).
- [ ] **Result you see.** A message carrying any marker in a normal run is an ordinary message: no escalation, no forced verdict.
- [ ] **Unit.** Each marker is ignored with the flag unset and honoured with it set. The flag set without `SIDIS_LIVE_RUN` refuses to start, from the environment and from `.env`, through both entry points.
- [ ] **Live.** Every existing scenario passes with the flag where it needs it. A new check: the bot without the flag receives each marker and creates no escalation and no non-default verdict.
- [ ] **Perf.** Applies (reply path).
- [ ] **Review gate.** Safety-critical. Waits for operator review.

### 29 `anthropic`

- [ ] **Depends on.** 06 merged.
- [ ] **Change.** `src/sidis/llm.py` gains an Anthropic adapter behind the existing provider interface. The Teacher model (`claude-sonnet-5-5`) and the Sentinel and guard model (`claude-haiku-5-5`) are config values. The API key is read from `.env` only, as a secret, and is never logged or echoed. The daily cost cap is a config value with a default of USD 5, enforced by PR 06's cap. The adapter is not wired into the `teacher` or `sentinel` nodes; the stubs stay.
- [ ] **Result you see.** No change in what the bot does. The adapter can make a call when asked.
- [ ] **Unit.** With the fake provider: request shape, model selection per role, cost accounting against the cap, refusal past the cap, errors mapped to the client's error types, no key in any log or exception.
- [ ] **Live.** `tools/live/anthropic_smoke.py` makes one real call per model with synthetic text only and prints the model, token counts and cost. The operator runs it with the key in `.env`.
- [ ] **Perf.** n/a. Not on the reply path.
- [ ] **Review gate.** No interaction change.

### 30 `db-hygiene`

- [ ] **Depends on.** 02 merged. Closes issues #17 and #22.
- [ ] **Change.** A migration makes the slice columns NOT NULL to match the models (after checking no NULL rows exist), and the model-to-database parity test covers every table. `rules.py` matches its CHECK constraints (a DEMONSTRATED state needs EVALUATED evidence and a level; `pass_level` and `independent_performance` are validated), and `ck_audit_reason_not_blank` rejects whitespace-only reasons. The rule functions stay unwired; PR 14 wires them.
- [ ] **Result you see.** No change in what the bot does.
- [ ] **Unit.** One test per item in #17 and #22; migrations up, down and up clean.
- [ ] **Live.** Every existing scenario passes.
- [ ] **Perf.** n/a. No change on the reply path.
- [ ] **Review gate.** No interaction change.

### 31 `hygiene`

- [ ] **Depends on.** 24 merged. Closes issues #11, #18, #26 and #27.
- [ ] **Change.** The items in those issues: live workdirs removed after a run and the fake-server call list kept in the report (#11); fixed-reply front matter rejects duplicate keys and empty bodies, and startup logs the prompts folder, each file's sha256, and any override at WARNING (#18); `setup.sh` keeps Redis data when Redis is stopped (#26); a Complete decision at the attempt cap only acks, and commit-at-cap is bounded (#27). The stub category item in #11 is already handled by PR 12.
- [ ] **Result you see.** No change in what a learner sees.
- [ ] **Unit.** One test per item.
- [ ] **Live.** Every existing scenario passes, and `retry` covers the cap cases.
- [ ] **Perf.** n/a for the reply path; the cap changes run only at the cap.
- [ ] **Review gate.** No interaction change.

### 32 `independent-performance`

- [ ] **Depends on.** 30 merged. Comes from the operator's decision on PR 30's verdict: independent performance means no assistance at all, as `docs/specs/schema.md` defines it ("Whether evaluated response required no assistance on that task").
- [ ] **Change.** Migration 0010 adds `ck_evidence_independent_means_unassisted` on `competence_evidence`: `NOT independent_performance OR assistance_level = 'NONE'`. It counts violating rows first and stops with the count, changing nothing. The model declares the same expression. `rules.py` flags `independent_performance` true with any assistance other than NONE, replacing the HIGH-only check. The rule functions stay unwired.
- [ ] **Result you see.** No change in what the bot does.
- [ ] **Unit.** Rules and database agree on all eight combinations of `independent_performance` and `assistance_level`; 0010 refuses on a violating row and upgrades, downgrades and upgrades clean; the model and migration use one expression.
- [ ] **Live.** Every existing scenario passes.
- [ ] **Perf.** n/a. No change on the reply path.
- [ ] **Review gate.** No interaction change.

## Blocked PRs

These PRs are not planned in detail. Each one stays blocked until its listed decision or spec exists. Safety-critical ones join the safety chain in the order they unblock, still one at a time.

| Id | Title | Safety-critical | Blocked on |
| --- | --- | --- | --- |
| 14 | `commit-rules`: allowed transitions, field permissions, `StateTransitionAudit` rows, §6 rules wired into `commit` | yes | `docs/specs/orchestrator.md` |
| 15 | `session`: session start, inactivity timeout, explicit end, phase selection, admin kill switch | no | `docs/specs/orchestrator.md`; security checklist owner for admin bot access |
| 16 | `distress`: classification thresholds, alert routing to the named person and backup, session handling after an IMMEDIATE alert, approved safe reply, escalation acknowledgement in the admin bot | yes | `docs/policy/wellbeing.md`; who receives safeguarding alerts and the backup |
| 17 | `teacher-llm`: real Teacher replies and evidence-linked proposals, retrieval over approved resources with pgvector | no | LLM provider and models; approved curriculum content and rubrics (open question 8); field permissions from the orchestrator spec |
| 18 | `sentinel-llm`: real Sentinel verdicts against approved rubrics | yes | LLM provider and models; approved rubrics |
| 19 | `examiner`: subgraph, separate store, `sidis_examiner` role, pre-test and post-test | yes | `docs/specs/examiner.md` |
| 20 | `evals`: Teacher and Sentinel quality evals | no | human-labelled cases from the subject expert; 17 and 18. Gold labels are never fabricated. |
| 21 | `review-retention`: nightly review and learner-data retention jobs | no | no spec defines the nightly review's content or any retention period; the DIGEST tier in the wellbeing policy |
| 22 | `pilot-readiness`: enrolment of real learners | yes | the institutional storage decision; guardian consent and age checks; `docs/policy/wellbeing.md`; security checklist owners; approved fixed replies |

## What stays unproven

- Every agent is a stub or rule-based. Nothing here shows that sidis teaches well or that the Sentinel judges well. That needs 17, 18, and 20.
- The perf budget of 1000 ms p95 and the 25% regression margin are guesses until PR 01 measures the first baseline. Real model latency will dominate once 17 lands, and the budget must be reset then.
- The rule-based guards are proven only against the red-team fixtures in 05. Fixture coverage is not coverage of real student behavior.
- The fake Telegram server models getUpdates retention as the Bot API documents it and as aiogram 3.34.0 uses it. The operator check in PR 13 is the only run against the real Bot API, and it does not exercise a crash. Redelivery after a real crash or network loss stays modelled, not observed.
- A crash at `during_send` produces a duplicate reply by design. Power loss can lose about one second of receipts that Redis had not flushed to disk.
- Recovery reruns unfinished nodes. With stub agents the rerun produces the same reply. With real LLM agents (17, 18), a rerun produces a different draft, which is safe only because nothing was sent before the crash.
- CI runs on Ubuntu with apt packages, and the Mac mini runs Homebrew packages. PR 04's live box is the only check on macOS.
- A message that PR 24 abandons after 3 retries leaves no turn rows, because `commit` never ran for it. The log line with its `learner_key` and `update_id` is its only record. If the failure happens in `commit` after the reply was sent, the learner saw a reply that the database does not hold.
- A crash during `send` on a turn's last allowed attempt delivers the reply and then abandons the turn at restart, so the database lacks rows for a reply the learner received.
- PR 25 treats only a missing chat ID and a Telegram 403 as definitive non-delivery. Other refusals that Telegram may return are retried by PR 24 and then abandoned, not recorded as UNDELIVERED.
