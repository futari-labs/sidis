# Changes from the original .docx specs

The three eMKO specs were converted from Word to markdown in December 2026. Wording is unchanged except for the items below, which come from the November 2026 review. Every numbered instruction is still at most 20 words.

## All three docs
- Added a note mapping "Orchestrator" to this codebase: the LangGraph graph in `src/sidis/graph/`, where only the `commit` node writes learner state.

## teacher.md
- **Instruction 63** was "Assign one primary scaffold category: Diagnostic, Instructional/Guidance, or Evaluation." That conflicted with 67, which adds SOCIAL_RAPPORT. It now reads "Assign each pedagogical turn one primary scaffold category…".
- **Field table** split in two. `assistance_level` and `affective_cue` moved out of the per-chunk state table into "Evidence fields recorded elsewhere", matching the schema (CompetenceEvidence and AffectiveCue).
- **Scaffolding types listed.** `scaffolding_need` became `scaffolding_need_type` (PREREQUISITE / CONCEPTUAL / PROCEDURAL / STRATEGIC / NONE / UNKNOWN) and `scaffolding_intensity` (LOW / MODERATE / HIGH / UNKNOWN), the schema's values.
- Added `evaluation_completed` and `last_evidence_id` to the state table. Instruction 47 already used `evaluation_completed`.

## sentinel.md
- **Instruction 09** now points to the input/output guards and the application security checklist (`docs/policy/security-checklist.md`) instead of "separately configured security policies", which didn't exist.
- Scope note: the Sentinel reviews Teacher turns only.
- Review dispositions: REVISE states the limit of 2 revisions; ESCALATE creates an `EscalationItem`.
- Evidence-check table lists the scaffolding type values.

## schema.md
- **`competence_status` aligned.** CompetenceEvidence used PROVISIONAL / EVALUATED / INSUFFICIENT_EVIDENCE; it now uses NOT_ASSESSED / PROVISIONAL / EVALUATED like LearnerChunkState. An unscoreable attempt is NOT_ASSESSED with a NULL level.
- **`turn_status`** (DRAFT / DELIVERED / REJECTED) added to ConversationTurn, so rejected drafts never count toward scaffolding exposure.
- **`turn_status` gains UNDELIVERED** (2026-12-05, operator decision): a teacher reply that passed the output guard but that Telegram never received. Like DRAFT and REJECTED, it never counts toward scaffolding exposure (§6).
- **`revision_number`** added to SentinelReview.
- **New tables:** IdentityMap (separate restricted store), ConsentRecord, EscalationItem.
- New validation rules for the above, and a "Not in this schema" note for LangGraph checkpoint tables and Examiner data.

## Still to write
- `docs/specs/orchestrator.md`: allowed state transitions, field permissions, session rules.
- `docs/specs/examiner.md`: Examiner behaviour, its store and DB role.
- `docs/policy/wellbeing.md`: distress tiers, who is alerted, backup, response times.
- `docs/policy/security-checklist.md`: secrets, admin bot access, log access, leak response owner.
