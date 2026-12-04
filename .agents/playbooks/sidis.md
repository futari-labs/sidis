---
extends: multi-phase-plan, feature, autopilot-full, autopilot-stack
when: Planning, building, verifying or reviewing any part of sidis, the AI teacher in this repository.
---

# sidis

Safety-critical PRs in this repository are: graph wiring and the graph path test, the commit node and its transition rules, the input and output guards and the distress path, the Sentinel revise loop, and Examiner isolation.

- **Before** "Write the plan file." read CLAUDE.md, docs/brief.md, docs/specs/ and docs/policy/. Treat the brief's settled decisions as decided. A spec marked NOT YET WRITTEN blocks every PR that needs it, so list those PRs as blocked and do not plan their behavior.
- **In** "Write the plan file." save the plan as docs/plan.md. Make the first PR the vertical slice in docs/brief.md, with the graph path test in it. Tag each safety-critical PR, and chain the safety-critical PRs with dependencies so no two are in flight at once.
- **After** "A PR that changes an interaction waits for the operator's review before merge." every safety-critical PR also waits for the operator's review. The live box drives fake Telegram updates through the running bot against real Postgres and Redis, with synthetic learners only. The perf box applies to PRs on the reply path and measures reply time with stubbed model calls; other PRs mark it n/a with a reason.
- **Before** "Delegate code-writing to a subagent" put CLAUDE.md's architecture rules and the paths of the relevant docs/specs/ files in the delegate's brief.
- **After** "Run owners in parallel off trunk, never stacked," start a safety-critical owner only when no other safety-critical PR is open, so the operator reviews them one at a time.
- **In** "Block a PR only for a problem you can show" also block a PR that weakens, skips or deletes the graph path test, writes learner state outside the commit node, imports Examiner code from Teacher or Sentinel code, logs a Telegram ID, or adds real student data.
