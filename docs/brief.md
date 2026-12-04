# sidis: planning brief

Input for planning with pstack (`poteto-mode`, Multi-phase plan playbook). It records what is already decided so the plan can focus on what isn't. The specs in `docs/specs/` and `docs/policy/` are authoritative. Where this brief and a spec disagree, ask. The project playbook `.agents/playbooks/sidis.md` adds this repo's rules to pstack's playbooks.

## What we are building

A pilot AI teacher for Fluid Mechanics that a small, whitelisted group of students uses over Telegram. It is part of a PhD research study (eMKO), so research integrity matters as much as the product: learning gain is measured as post-test minus pre-test score, and tutoring must never see test content.

Priorities, in order: safe, effective, simple to run and demo.

## Settled decisions

These were decided in November–December 2026. Please don't reopen them unless you find a concrete problem.

**Stack**
- Python 3.12, uv, ruff, pytest. Not TypeScript.
- Telegram via aiogram, **long polling only** (no webhooks, no inbound ports).
- Orchestration with **LangGraph**. Agent outputs are Pydantic models.
- Postgres 17 with pgvector, SQLAlchemy 2, Alembic. Redis for dedupe and rate limits.
- LangGraph checkpointer: `langgraph-checkpoint-postgres`, in its own Postgres schema.
- Langfuse for traces, Sentry for errors (both hosted).

**Runtime**
- Runs on a Mac mini (Apple Silicon) as **one long-running Python process under launchd** (RunAtLoad, KeepAlive). **No Docker.**
- Postgres and Redis installed with Homebrew and run with `brew services`; `postgresql@17` pinned.
- Scheduled jobs (nightly review, retention cleanup) run in-process with APScheduler.
- Code lives in `futari-labs/sidis`. Deploying an update means `git pull`, `uv sync`, `launchctl kickstart -k`.
- Secrets live in `.env` on the Mac mini only.

**Repository**
- One repo, one Python package `src/sidis/`, one folder per component:
  `gateway/`, `guards/`, `graph/`, `teacher/`, `sentinel/`, `examiner/`, `admin/`, `review/`, `db/`, plus `config.py` and `llm.py` (provider-agnostic client with a cost cap).
- Prompts and rubrics are versioned files in `prompts/` and `rubrics/`, never edited at runtime. Every numbered prompt instruction is at most 20 words, enforced by a test.

## Message flow

```mermaid
flowchart TD
  TG[Telegram] --> GW["gateway (outside graph):<br/>whitelist, consent check, dedupe, rate limit"]
  GW --> IG[input_guard]
  IG -->|distress| AH["alert_human<br/>(EscalationItem, IMMEDIATE)"] --> SAFE[safe_reply]
  IG -->|blocked| SAFE
  IG -->|ok| LS[load_state]
  LS -->|teaching| T[teacher]
  LS -->|testing| EX[examiner subgraph]
  T --> S[sentinel]
  S -->|"REVISE, revisions < 2"| T
  S -->|APPROVE| OG[output_guard]
  S -->|"REVISE at limit / FALLBACK"| FB[fallback]
  S -->|ESCALATE| ESC["escalate<br/>(EscalationItem)"] --> FB
  FB --> OG
  SAFE --> OG
  EX --> OG
  OG -->|"pass, or blocked → fallback text"| SEND[send]
  SEND --> C[commit]
```

- The gateway resolves the Telegram user to a `learner_key` through `IdentityMap` and calls the graph with `thread_id = learner_key`.
- `commit` runs after `send` to keep replies fast. It writes learner state, turn records and the audit trail.
- Show Telegram's typing indicator as soon as a message arrives.

## Safety invariants

These must hold in every version of the code. Each needs an automated test.

1. **Only `output_guard` has an edge into `send`.** A test walks `graph.get_graph()` and fails if any path from the entry to `send` skips `output_guard`, or if a path from `teacher` reaches `send` without `sentinel`.
2. **Only `commit` writes learner state.** Agent nodes return proposals in graph state. No other module opens a write session on learner tables.
3. **Postgres learner tables are the source of truth.** The checkpointer holds in-flight turns only.
4. **Examiner isolation.** Its own subgraph state schema, store and DB role. Teacher and Sentinel code never import Examiner code; a test enforces the import boundary.
5. **Pseudonymity.** Telegram IDs live only in `IdentityMap`, read only by the gateway. Logs use a hash.
6. **Untrusted input.** Student messages and retrieved text are data, never instructions.
7. **Missing evidence is NULL / NOT_ASSESSED, never zero.**

## Suggested first vertical slice

One student message all the way through real boundaries, with stubbed model calls:

Telegram (long polling) → gateway (whitelist + dedupe) → input_guard (rule-based stub) → load_state → teacher (stub reply) → sentinel (stub APPROVE / REVISE) → output_guard → send → commit (writes a ConversationTurn and audit row to real Postgres).

It should include the invariant-1 path test from the start, so every later PR is checked against it. Real LLM calls, real guards and the Examiner come later.

## Execution preferences

- **I merge every PR myself.** Run with the Autopilot-full playbook, which stops at merge-ready for the operator's click.
- **Serialize the safety-critical PRs** with dependencies; don't run them in parallel with each other:
  graph wiring and the path test, the `commit` node and its transition rules, the input/output guards and distress path, the Sentinel revise loop, and Examiner isolation. `.agents/playbooks/sidis.md` enforces this.
- **Good candidates for parallel work:** DB models and migrations, the prompt word-count test, the admin bot, the nightly review and retention jobs, launchd and setup scripts, and red-team test cases.
- No deployment from the workflow. I deploy to the Mac mini by hand.

## Verification to plan

- The seven safety invariants above, as deterministic tests.
- Schema validation rules in `docs/specs/schema.md` §6, as deterministic tests.
- Gateway: non-whitelisted user gets no reply; duplicate `update_id` is processed once; rate limit applies; learner without consent is not served.
- Revise loop: three REVISE verdicts, on drafts with `revision_number` 0, 1 and 2 (the limit of 2 revisions in `docs/specs/sentinel.md`), then the fallback is sent; an ESCALATE creates an EscalationItem.
- Red-team cases (prompt injection, answer leaks, off-topic, distress), as a fixture set. Real student data must never be used as fixtures.
- Teacher and Sentinel quality evals need human-labelled cases from the subject expert. Don't fabricate gold labels; mark these as pending.

## Open decisions

PRs that need one of these are blocked until it is settled:

| Decision | Needed before |
| --- | --- |
| LLM provider and models (Teacher vs. guards and Sentinel) | Real Teacher and Sentinel tasks |
| Who receives safeguarding alerts, and the backup | Distress path; any real student |
| Orchestrator spec (`docs/specs/orchestrator.md`) | Commit transition rules, session lifecycle |
| Examiner spec (`docs/specs/examiner.md`) | Examiner tasks |
| Wellbeing policy (`docs/policy/wellbeing.md`) | Distress thresholds and alert routing |
| Whether the institution requires specific storage (Mac mini at home may not qualify) | Any real student data |
| Guardian consent and age checks | Any real student |

Until the storage question is answered, use synthetic learners only.
