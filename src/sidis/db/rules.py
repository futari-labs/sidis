"""The validation rules of docs/specs/schema.md section 6, as pure functions.

Each rule returns a list of Violation. An empty list means the record passes. Nothing here reads
or writes the database. Wiring into `commit` is a later PR. Where a rule fits one row, the table
also carries a CHECK constraint with the same meaning.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from .models import (
    NONINSTRUCTIONAL_CATEGORIES,
    REVISION_LIMIT,
    AssistanceLevel,
    CompetenceStatus,
    ConsentType,
    InstructionalState,
    LearnerState,
    TurnStatus,
)
from .models.records import (
    AffectiveCueData,
    CompetenceEvidenceData,
    ConsentRecordData,
    LearnerChunkStateData,
    SentinelReviewData,
    StateTransitionAuditData,
    TurnData,
)


class RuleId(StrEnum):
    LEVEL_RANGE = "LEVEL_RANGE"
    NOT_ASSESSED_IS_BLANK = "NOT_ASSESSED_IS_BLANK"
    DEMONSTRATED_NEEDS_EVIDENCE = "DEMONSTRATED_NEEDS_EVIDENCE"
    COMPLETION_NOT_DEMONSTRATION = "COMPLETION_NOT_DEMONSTRATION"
    CUE_EXPIRES_BY_SESSION_END = "CUE_EXPIRES_BY_SESSION_END"
    CUE_NOT_CARRIED_OVER = "CUE_NOT_CARRIED_OVER"
    NONINSTRUCTIONAL_NOT_RELEVANT = "NONINSTRUCTIONAL_NOT_RELEVANT"
    ONLY_DELIVERED_RELEVANT = "ONLY_DELIVERED_RELEVANT"
    REVISION_LIMIT = "REVISION_LIMIT"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    TRANSITION_TRACEABLE = "TRANSITION_TRACEABLE"
    INDEPENDENT_MEANS_UNASSISTED = "INDEPENDENT_MEANS_UNASSISTED"


@dataclass(frozen=True)
class Violation:
    rule: RuleId
    message: str


def _fail(rule: RuleId, message: str) -> list[Violation]:
    return [Violation(rule, message)]


def competence_level_in_range(level: int | None) -> list[Violation]:
    """A NULL level is valid and means not scored. It never reads as an incorrect answer."""
    if level is None or 0 <= level <= 3:
        return []
    return _fail(RuleId.LEVEL_RANGE, f"competence_level {level} is outside 0 to 3")


def not_assessed_is_blank(
    status: CompetenceStatus, level: int | None, evaluation_completed: bool = False
) -> list[Violation]:
    """NOT_ASSESSED needs a NULL level and, on a chunk state, evaluation_completed false."""
    if status is not CompetenceStatus.NOT_ASSESSED:
        return []
    out: list[Violation] = []
    if level is not None:
        out.append(Violation(RuleId.NOT_ASSESSED_IS_BLANK, f"NOT_ASSESSED has level {level}"))
    if evaluation_completed:
        out.append(
            Violation(RuleId.NOT_ASSESSED_IS_BLANK, "NOT_ASSESSED has evaluation_completed true")
        )
    return out


def demonstrated_state_is_complete(state: LearnerChunkStateData) -> list[Violation]:
    """The row-level part of DEMONSTRATED, as ck_state_demonstrated_has_evaluated_evidence has it.

    The state itself must be EVALUATED, carry a level, and point at an evidence record.
    """
    if state.learner_state is not LearnerState.DEMONSTRATED:
        return []
    rule = RuleId.DEMONSTRATED_NEEDS_EVIDENCE
    problems = []
    if state.competence_status is not CompetenceStatus.EVALUATED:
        problems.append(f"DEMONSTRATED state status is {state.competence_status}, not EVALUATED")
    if state.competence_level is None:
        problems.append("DEMONSTRATED state has no competence_level")
    if state.last_evidence_id is None:
        problems.append("DEMONSTRATED state has no last_evidence_id")
    return [Violation(rule, p) for p in problems]


def check_state(state: LearnerChunkStateData) -> list[Violation]:
    return [
        *competence_level_in_range(state.competence_level),
        *not_assessed_is_blank(
            state.competence_status, state.competence_level, state.evaluation_completed
        ),
        *demonstrated_state_is_complete(state),
    ]


def independent_means_unassisted(evidence: CompetenceEvidenceData) -> list[Violation]:
    """Independent performance means no assistance at all, as the evidence table's CHECK has it."""
    if evidence.independent_performance and evidence.assistance_level is not AssistanceLevel.NONE:
        return _fail(
            RuleId.INDEPENDENT_MEANS_UNASSISTED,
            f"independent performance with {evidence.assistance_level} assistance",
        )
    return []


def check_evidence(evidence: CompetenceEvidenceData) -> list[Violation]:
    return [
        *competence_level_in_range(evidence.competence_level),
        *not_assessed_is_blank(evidence.competence_status, evidence.competence_level),
        *independent_means_unassisted(evidence),
    ]


def demonstrated_is_supported(
    state: LearnerChunkStateData,
    evidence: CompetenceEvidenceData | None,
    pass_level: int,
) -> list[Violation]:
    """DEMONSTRATED needs the state's own EVALUATED, independent evidence at or above pass_level.

    pass_level comes from the approved rubric, which this repo does not hold yet, so the caller
    supplies it and it must lie in 0 to 3. A NULL evidence level never satisfies it, even when
    pass_level is 0. Independent performance with any assistance is a contradiction, so it fails.
    """
    if state.learner_state is not LearnerState.DEMONSTRATED:
        return []
    rule = RuleId.DEMONSTRATED_NEEDS_EVIDENCE
    out = demonstrated_state_is_complete(state)
    if not 0 <= pass_level <= 3:
        out.append(Violation(RuleId.LEVEL_RANGE, f"pass_level {pass_level} is outside 0 to 3"))
    if evidence is None:
        return [*out, Violation(rule, "DEMONSTRATED has no evidence record")]
    problems = []
    if evidence.evidence_id != state.last_evidence_id:
        problems.append("evidence is not the state's last_evidence_id")
    if (evidence.learner_key, evidence.chunk_id) != (state.learner_key, state.chunk_id):
        problems.append("evidence belongs to another learner or chunk")
    if evidence.competence_status is not CompetenceStatus.EVALUATED:
        problems.append(f"evidence status is {evidence.competence_status}, not EVALUATED")
    if evidence.competence_level is None:
        problems.append("evidence has no competence_level")
    elif evidence.competence_level < pass_level:
        problems.append(f"evidence level {evidence.competence_level} is below {pass_level}")
    if not evidence.independent_performance:
        problems.append("evidence is not independent performance")
    elif evidence.assistance_level is not AssistanceLevel.NONE:
        problems.append(
            f"evidence claims independent performance with {evidence.assistance_level} assistance"
        )
    return [*out, *(Violation(rule, p) for p in problems)]


def completion_does_not_promote(
    prior: LearnerChunkStateData,
    next_: LearnerChunkStateData,
    evidence: CompetenceEvidenceData | None,
    pass_level: int,
) -> list[Violation]:
    """Reaching COMPLETED must not by itself move learner_state to DEMONSTRATED."""
    completes = (
        prior.instructional_state is not InstructionalState.COMPLETED
        and next_.instructional_state is InstructionalState.COMPLETED
    )
    promotes = (
        prior.learner_state is not LearnerState.DEMONSTRATED
        and next_.learner_state is LearnerState.DEMONSTRATED
    )
    if not (completes and promotes):
        return []
    if demonstrated_is_supported(next_, evidence, pass_level):
        return _fail(
            RuleId.COMPLETION_NOT_DEMONSTRATION,
            "COMPLETED promoted learner_state to DEMONSTRATED without supporting evidence",
        )
    return []


def cue_expires_by_session_end(
    cue: AffectiveCueData, session_ended_at: datetime | None
) -> list[Violation]:
    """An open session (no end yet) puts no bound on expires_at; its close sets one."""
    if session_ended_at is None or cue.expires_at <= session_ended_at:
        return []
    return _fail(RuleId.CUE_EXPIRES_BY_SESSION_END, "cue expires after its session ends")


def cue_is_active(cue: AffectiveCueData, current_session_id: UUID, now: datetime) -> bool:
    """A cue from an earlier session is never active, whatever its expires_at says."""
    return cue.session_id == current_session_id and now < cue.expires_at


def turn_relevance_is_valid(turn: TurnData) -> list[Violation]:
    if not turn.pedagogically_relevant:
        return []
    out: list[Violation] = []
    if turn.turn_category in NONINSTRUCTIONAL_CATEGORIES:
        out.append(
            Violation(
                RuleId.NONINSTRUCTIONAL_NOT_RELEVANT,
                f"{turn.turn_category} turn is marked pedagogically relevant",
            )
        )
    if turn.turn_status is not TurnStatus.DELIVERED:
        out.append(
            Violation(
                RuleId.ONLY_DELIVERED_RELEVANT,
                f"{turn.turn_status} turn is marked pedagogically relevant",
            )
        )
    return out


def scaffold_exposure_count(turns: Iterable[TurnData]) -> int:
    """Counts only delivered, instructional turns flagged relevant, whatever else is flagged."""
    return sum(
        1
        for t in turns
        if t.pedagogically_relevant
        and t.turn_status is TurnStatus.DELIVERED
        and t.turn_category not in NONINSTRUCTIONAL_CATEGORIES
    )


def revision_within_limit(review: SentinelReviewData) -> list[Violation]:
    if 0 <= review.revision_number <= REVISION_LIMIT:
        return []
    return _fail(
        RuleId.REVISION_LIMIT,
        f"revision_number {review.revision_number} is outside 0 to {REVISION_LIMIT}",
    )


def consent_allows_service(
    learner_key: str,
    consents: Sequence[ConsentRecordData],
    now: datetime,
    guardian_required: bool,
) -> list[Violation]:
    """Serve only with active LEARNER consent, plus active GUARDIAN consent where required.

    Records of any other learner are ignored, so no learner is served on another's consent.
    A record is active from given_at until withdrawn_at. Whether a guardian is required is a
    policy the caller supplies. A learner who withdrew and later consented again has a new record.
    """

    def active(kind: ConsentType) -> bool:
        return any(
            c.learner_key == learner_key
            and c.consent_type is kind
            and c.given_at <= now
            and (c.withdrawn_at is None or now < c.withdrawn_at)
            for c in consents
        )

    needed = [ConsentType.LEARNER, *([ConsentType.GUARDIAN] if guardian_required else [])]
    return [
        Violation(RuleId.CONSENT_REQUIRED, f"no active {kind} consent")
        for kind in needed
        if not active(kind)
    ]


def transition_is_traceable(audit: StateTransitionAuditData) -> list[Violation]:
    """Every proposal, rejected ones included, keeps a stated reason."""
    if audit.reason.strip():
        return []
    return _fail(RuleId.TRANSITION_TRACEABLE, f"{audit.commit_status} transition has no reason")
