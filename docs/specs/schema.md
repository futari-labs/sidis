# eMKO | Learner-State Database Schema

Implementation draft | Relational model with evidence provenance | Engineer review recommended

> Converted from `eMKO_Sample_Database_Schema.docx` (November 2026), with the review fixes listed in `docs/specs/CHANGES.md`.
> In this codebase, "Orchestrator" means the LangGraph graph in `src/sidis/graph/`. Only its `commit` node writes the tables below.

**Purpose.** Represent Personal Diagnostic findings (current understanding, scaffolding needs, provisional affective cues) without overloading one learner_state field. Keep instructional decisions auditable while preserving independent research assessment and analysis.

## 1. Core design decisions

- Use a pseudonymous learner_key. Store no student administrative identifiers, historical LMS records, or formal test scores in the tutor database.
- Keep the Telegram user ID → learner_key mapping in a separate restricted store (`IdentityMap`), readable only by the gateway's DB role.
- Store one current snapshot per learner × learning chunk; preserve evidence and transitions in append-only tables.
- Maintain instructional_state and learner_state independently, and score competence against an approved objective-specific rubric.
- Use one competence_status enum everywhere: NOT_ASSESSED, PROVISIONAL, EVALUATED. Missing evidence is never a zero score.
- Keep scaffolding_need (type and intensity) separate from competence and record session-scoped affective cues as events.
- Allow Teacher to propose updates, Sentinel to verify, and Orchestrator to commit authorized updates; retain audit records.
- Record drafts and rejected drafts as turns with a turn_status, so only delivered turns count toward scaffolding exposure.

## 2. Relationships at a glance

Learner 1→many Session, LearnerChunkState and ConsentRecord. LearningChunk 1→many LearnerChunkState and CompetenceEvidence. Session 1→many ConversationTurn, AffectiveCue and EscalationItem. ConversationTurn links to evidence and verification. SentinelReview may create an EscalationItem. Changes append to StateTransitionAudit. IdentityMap 1→1 Learner, in a separate restricted store.

## 3. Proposed entities and fields

### Learner

Identity and voluntary personalization

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| learner_key | VARCHAR(64), PK | Pseudonymous key only |
| voluntary_interest | VARCHAR(120), nullable | Optional hobby or sport; learner-provided |
| created_at | TIMESTAMP | Audit metadata |

### IdentityMap *(added; separate restricted store)*

Telegram identity → pseudonymous key. A Telegram user ID is personal data.

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| telegram_user_id | BIGINT, PK | Telegram account; never copied into other tables or logs |
| learner_key | VARCHAR(64), UNIQUE | Pseudonymous key used everywhere else |
| created_at | TIMESTAMP | Enrolment time |
| revoked_at | TIMESTAMP NULL | Set on withdrawal or removal from the whitelist |

Kept in a separate schema or database with its own DB role. Only the gateway reads it; the tutor, Sentinel and Examiner roles cannot.

### ConsentRecord *(added)*

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| consent_id | UUID, PK | Unique record |
| learner_key | FK → Learner | Whose participation this covers |
| consent_type | ENUM | LEARNER / GUARDIAN |
| consent_version | VARCHAR(20) | Version of the consent form agreed to |
| given_at | TIMESTAMP | When consent was recorded |
| withdrawn_at | TIMESTAMP NULL | Set on withdrawal; tutoring stops for that learner |
| recorded_by | VARCHAR(80) | Researcher who recorded it |

Signed forms stay offline or in institutional storage; this table records only that consent exists. A learner with no active consent (or no active guardian consent where required) must not be served.

### LearningChunk

Approved curriculum and rubric anchor

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| chunk_id | VARCHAR(80), PK | Stable chunk identifier |
| objective_id | VARCHAR(80) | Approved learning outcome |
| rubric_version | VARCHAR(20) | Frozen during main data collection |
| rubric_criteria_json | JSON | Subject expert-approved 0–3 anchors and pass criteria |
| sequence_no | INTEGER | Expected lesson order |
| approved_resource_refs | JSON | Approved resource identifiers only |

### Session

Temporal boundary for rapport and affective cues

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| session_id | UUID, PK | Distinct study session |
| learner_key | FK → Learner | Authorized pseudonymous learner |
| started_at / ended_at | TIMESTAMP | Session timing and cue expiration |

Session close rules (for example inactivity timeout) belong in `docs/specs/orchestrator.md`.

### LearnerChunkState

Authoritative current snapshot per learner and chunk

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| learner_key, chunk_id | Composite PK; FKs | Exactly one current record per learner and chunk |
| instructional_state | ENUM | NOT_STARTED / IN_PROGRESS / COMPLETED |
| learner_state | ENUM | NOT_DEMONSTRATED / PARTIAL / DEMONSTRATED |
| competence_level | SMALLINT NULL | 0–3 if scoreable; NULL if insufficient evidence |
| competence_status | ENUM | NOT_ASSESSED / PROVISIONAL / EVALUATED |
| evaluation_completed | BOOLEAN | True after an objective-aligned formative check |
| scaffolding_need_type | ENUM | PREREQUISITE / CONCEPTUAL / PROCEDURAL / STRATEGIC / NONE / UNKNOWN |
| scaffolding_intensity | ENUM | LOW / MODERATE / HIGH / UNKNOWN |
| last_evidence_id | UUID NULL, FK | Evidence record behind current judgment |
| updated_at, version | TIMESTAMP, INTEGER | Concurrency control and audit |

### ConversationTurn

Raw conversation index; exclude noninstructional exposure

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| turn_id | UUID, PK | Stable message identifier |
| session_id, chunk_id | FKs | Links message to session and chunk |
| role | ENUM | LEARNER / TEACHER / SYSTEM |
| turn_status | ENUM | DRAFT / DELIVERED / REJECTED / UNDELIVERED *(added)* |
| turn_category | ENUM | DIAGNOSTIC / INSTRUCTIONAL_GUIDANCE / EVALUATION / SOCIAL_RAPPORT / ADMIN / TECHNICAL / SECURITY |
| guidance_strategy | VARCHAR(60) NULL | Hint, prompt, explanation, feedback, etc. |
| pedagogically_relevant | BOOLEAN | True only when included in scaffold-exposure coding |
| content_ref | VARCHAR(255) | Pointer to protected raw conversation, not unrestricted text |
| created_at | TIMESTAMP | Turn timing |

Learner turns are DELIVERED on receipt. Teacher drafts start as DRAFT and become DELIVERED or REJECTED after the Sentinel and output guard. UNDELIVERED is a teacher reply that passed the output guard but that Telegram never received, for example because the learner's identity was revoked mid-turn or the learner blocked the bot.

### CompetenceEvidence

Repeatable objective-specific evidence, not formal exam scores

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| evidence_id | UUID, PK | Unique evidence record |
| learner_key, chunk_id | FKs | Learner and learning chunk |
| source_turn_id | FK → ConversationTurn | Learner reasoning or work assessed |
| evidence_phase | ENUM | DIAGNOSTIC / GUIDANCE / EVALUATION |
| rubric_version | VARCHAR(20) | Rubric used for classification |
| competence_level | SMALLINT NULL | 0–3; NULL if unscoreable |
| competence_status | ENUM | NOT_ASSESSED / PROVISIONAL / EVALUATED *(aligned; was PROVISIONAL / EVALUATED / INSUFFICIENT_EVIDENCE)* |
| independent_performance | BOOLEAN | Whether evaluated response required no assistance on that task |
| assistance_level | ENUM | NONE / LOW / MODERATE / HIGH |
| criterion_results_json | JSON | Evidence linked to rubric criteria |
| recorded_at | TIMESTAMP | Evidence date and time |

A learner attempt that cannot be scored is recorded with competence_status NOT_ASSESSED and competence_level NULL.

### AffectiveCue

Provisional, session-scoped observation; not a diagnosis

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| cue_id | UUID, PK | Unique observation |
| session_id, source_turn_id | FKs | Exact learner statement supporting cue |
| cue_type | ENUM | FRUSTRATION / UNCERTAINTY / CONFIDENCE / OTHER_EXPRESSED |
| evidence_basis | ENUM | EXPLICIT_LEARNER_STATEMENT / CONTEXTUAL_PROVISIONAL |
| expires_at | TIMESTAMP | No later than session end unless reconfirmed |
| recorded_at | TIMESTAMP | Audit metadata |

### StateTransitionAudit

Append-only record of validated instructional changes

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| transition_id | UUID, PK | Unique proposed or committed change |
| learner_key, chunk_id | FKs | Affected learner and chunk |
| prior_state_json, next_state_json | JSON | States and instructional needs before/after |
| supporting_evidence_id | FK → CompetenceEvidence NULL | Evidence supporting state change |
| verifier_review_id | FK → SentinelReview NULL | Verification decision |
| commit_status | ENUM | PROPOSED / COMMITTED / REJECTED |
| reason, occurred_at | TEXT, TIMESTAMP | Reason and transaction time |

### SentinelReview

Pedagogical verdict and revisions

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| review_id | UUID, PK | Stable independent verification |
| proposed_turn_id | FK → ConversationTurn NULL | Response or update reviewed |
| revision_number | SMALLINT | 0 for the first draft, then 1, 2 *(added)* |
| verdict | ENUM | APPROVE / REVISE / ESCALATE / FALLBACK |
| rule_ids_json | JSON | Applicable verification rules |
| evidence_refs_json | JSON | Supporting learner evidence |
| revision_reason, reviewed_at | TEXT, TIMESTAMP | Review outcome and timestamp |

### EscalationItem *(added)*

Queue for human review: Sentinel ESCALATE verdicts and input-guard distress alerts.

| Field | Type / constraint | Purpose |
| --- | --- | --- |
| escalation_id | UUID, PK | Unique item |
| learner_key | FK → Learner | Affected learner |
| session_id | FK → Session NULL | Session it arose in |
| source_turn_id | FK → ConversationTurn NULL | Triggering turn |
| review_id | FK → SentinelReview NULL | Set when raised by a Sentinel ESCALATE |
| source | ENUM | SENTINEL_ESCALATE / DISTRESS / ADMIN |
| severity | ENUM | IMMEDIATE / DIGEST |
| status | ENUM | OPEN / ACKNOWLEDGED / RESOLVED |
| assigned_to | VARCHAR(80) NULL | Named human owner |
| created_at, resolved_at | TIMESTAMP | Timing for response-time audit |
| resolution_note | TEXT NULL | What the human decided |

Which events are IMMEDIATE versus DIGEST, and who is assigned, is set by `docs/policy/wellbeing.md` (not yet written).

### Not in this schema

- **LangGraph checkpoint tables** live in their own Postgres schema (for example `langgraph`). They hold in-flight turn state only and are not authoritative. Never read learner state from them.
- **Examiner data** (test items, responses, pre/post scores) lives in a separate store with its own DB role, joined to learners only through a controlled pseudonymous mapping. See `docs/specs/examiner.md` (not yet written).

## 4. Example current state and supporting evidence

Illustrative data only. The rubric score and learner-state threshold must be approved by the module subject expert before deployment.

```json
{
  "learner_key": "L-001",
  "chunk_id": "Bernoulli_01",
  "instructional_state": "IN_PROGRESS",
  "learner_state": "PARTIAL",
  "competence_level": 2,
  "competence_status": "EVALUATED",
  "evaluation_completed": true,
  "scaffolding_need_type": "CONCEPTUAL",
  "scaffolding_intensity": "MODERATE",
  "last_evidence_id": "EV-0042"
}
```

Linked evidence example: EV-0042 scores a rubric-based Bernoulli explanation as 2 after a targeted hint (assistance LOW; independent false). A separate session-scoped affective event cites learner turn TURN-013 expressing uncertainty.

## 5. Commit, verification, and research boundary

- Teacher proposes the next response, competence estimate, scaffolding need, and state change with source-turn references.
- Sentinel verifies alignment with the approved rubric, evidence quality, independence, fading, and provisional affective-cue handling.
- Orchestrator validates allowable transitions and authorized field permissions, commits the snapshot, and writes StateTransitionAudit.
- Researchers independently code or verify conversation turns; the Teacher's self-labels and Sentinel judgments are not final research codes.
- Formal pretest and posttest results remain in a separate, institutionally approved research data store joined only by controlled pseudonymous mapping.
- Use access control, encryption, retention rules, and institutionally approved storage; do not assume an LLM verifier is a database security boundary.

## 6. Illustrative validation rules

- competence_level must be NULL or between 0 and 3; a NULL score must not imply an incorrect answer.
- learner_state DEMONSTRATED requires an EVALUATED evidence record satisfying the rubric and demonstrating sufficient independent performance.
- If competence_status is NOT_ASSESSED, competence_level should be NULL and evaluation_completed false.
- Instructional COMPLETED must not automatically change learner_state to DEMONSTRATED.
- AffectiveCue expires at session end; previous cues cannot automatically persist to future sessions.
- SOCIAL_RAPPORT and noninstructional turns must be excluded from pedagogically relevant scaffolding-exposure counts.
- Only DELIVERED turns may have pedagogically_relevant = true; DRAFT, REJECTED and UNDELIVERED turns never count toward exposure.
- SentinelReview.revision_number must not exceed the configured revision limit (2).
- No Telegram user ID appears outside IdentityMap.
- Learners without active consent are not served, and their withdrawal is honoured from withdrawn_at.
- Only the Orchestrator may commit state transitions; rejected proposals and revisions remain traceable.

## Provenance and limits

This is a proposed engineering schema derived from the user's eMKO prospectus, conceptual framework, Teacher/Sentinel instructions, and supplied scaffolding papers (Wood et al., 1976; Reiser, 2004; Puntambekar & Hübscher, 2005; Belland, 2011). Field names, scoring anchors, and verification statuses are design choices, not validated psychometric instruments.

*eMKO implementation specification | November 2026*
