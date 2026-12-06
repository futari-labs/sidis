import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from .core import Base, pg_enum
from .enums import (
    AssistanceLevel,
    CommitStatus,
    CompetenceStatus,
    ConsentType,
    CueType,
    EscalationSeverity,
    EscalationSource,
    EscalationStatus,
    EvidenceBasis,
    EvidencePhase,
    InstructionalState,
    LearnerState,
    ScaffoldingIntensity,
    ScaffoldingNeedType,
)

LEVEL_RANGE = "competence_level BETWEEN 0 AND 3"
# Every character `str.isspace` accepts, so this CHECK and `transition_is_traceable` agree.
WHITESPACE = r"\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
NOT_ASSESSED_HAS_NO_LEVEL = "competence_status <> 'NOT_ASSESSED' OR competence_level IS NULL"
INDEPENDENT_MEANS_UNASSISTED = "NOT independent_performance OR assistance_level = 'NONE'"


def now_column() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class ConsentRecord(Base):
    __tablename__ = "consent_record"
    __table_args__ = (
        CheckConstraint(
            "withdrawn_at IS NULL OR withdrawn_at >= given_at",
            name="ck_consent_withdrawn_after_given",
        ),
    )

    consent_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    learner_key: Mapped[str] = mapped_column(String(64), ForeignKey("learner.learner_key"))
    consent_type: Mapped[ConsentType] = mapped_column(pg_enum(ConsentType, "consent_type"))
    consent_version: Mapped[str] = mapped_column(String(20))
    given_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recorded_by: Mapped[str] = mapped_column(String(80))


class CompetenceEvidence(Base):
    __tablename__ = "competence_evidence"
    __table_args__ = (
        CheckConstraint(LEVEL_RANGE, name="ck_evidence_level_range"),
        CheckConstraint(NOT_ASSESSED_HAS_NO_LEVEL, name="ck_evidence_not_assessed_has_no_level"),
        CheckConstraint(
            INDEPENDENT_MEANS_UNASSISTED, name="ck_evidence_independent_means_unassisted"
        ),
    )

    evidence_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    learner_key: Mapped[str] = mapped_column(String(64), ForeignKey("learner.learner_key"))
    chunk_id: Mapped[str] = mapped_column(String(80), ForeignKey("learning_chunk.chunk_id"))
    source_turn_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("conversation_turn.turn_id"))
    evidence_phase: Mapped[EvidencePhase] = mapped_column(pg_enum(EvidencePhase, "evidence_phase"))
    rubric_version: Mapped[str] = mapped_column(String(20))
    competence_level: Mapped[int | None] = mapped_column(SmallInteger)
    competence_status: Mapped[CompetenceStatus] = mapped_column(
        pg_enum(CompetenceStatus, "competence_status")
    )
    independent_performance: Mapped[bool] = mapped_column(Boolean)
    assistance_level: Mapped[AssistanceLevel] = mapped_column(
        pg_enum(AssistanceLevel, "assistance_level")
    )
    criterion_results_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    recorded_at: Mapped[datetime] = now_column()


class LearnerChunkState(Base):
    __tablename__ = "learner_chunk_state"
    __table_args__ = (
        CheckConstraint(LEVEL_RANGE, name="ck_state_level_range"),
        CheckConstraint(
            "competence_status <> 'NOT_ASSESSED' "
            "OR (competence_level IS NULL AND NOT evaluation_completed)",
            name="ck_state_not_assessed_is_blank",
        ),
        CheckConstraint(
            "learner_state <> 'DEMONSTRATED' OR (competence_status = 'EVALUATED' "
            "AND competence_level IS NOT NULL AND last_evidence_id IS NOT NULL)",
            name="ck_state_demonstrated_has_evaluated_evidence",
        ),
        CheckConstraint("version >= 1", name="ck_state_version_positive"),
    )

    learner_key: Mapped[str] = mapped_column(
        String(64), ForeignKey("learner.learner_key"), primary_key=True
    )
    chunk_id: Mapped[str] = mapped_column(
        String(80), ForeignKey("learning_chunk.chunk_id"), primary_key=True
    )
    instructional_state: Mapped[InstructionalState] = mapped_column(
        pg_enum(InstructionalState, "instructional_state")
    )
    learner_state: Mapped[LearnerState] = mapped_column(pg_enum(LearnerState, "learner_state"))
    competence_level: Mapped[int | None] = mapped_column(SmallInteger)
    competence_status: Mapped[CompetenceStatus] = mapped_column(
        pg_enum(CompetenceStatus, "competence_status")
    )
    evaluation_completed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    scaffolding_need_type: Mapped[ScaffoldingNeedType] = mapped_column(
        pg_enum(ScaffoldingNeedType, "scaffolding_need_type")
    )
    scaffolding_intensity: Mapped[ScaffoldingIntensity] = mapped_column(
        pg_enum(ScaffoldingIntensity, "scaffolding_intensity")
    )
    last_evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("competence_evidence.evidence_id")
    )
    updated_at: Mapped[datetime] = now_column()
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class AffectiveCue(Base):
    __tablename__ = "affective_cue"

    cue_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    session_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("session.session_id"))
    source_turn_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("conversation_turn.turn_id"))
    cue_type: Mapped[CueType] = mapped_column(pg_enum(CueType, "cue_type"))
    evidence_basis: Mapped[EvidenceBasis] = mapped_column(pg_enum(EvidenceBasis, "evidence_basis"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = now_column()


class StateTransitionAudit(Base):
    __tablename__ = "state_transition_audit"
    __table_args__ = (
        CheckConstraint(f"reason ~ '[^{WHITESPACE}]'", name="ck_audit_reason_not_blank"),
    )

    transition_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    learner_key: Mapped[str] = mapped_column(String(64), ForeignKey("learner.learner_key"))
    chunk_id: Mapped[str] = mapped_column(String(80), ForeignKey("learning_chunk.chunk_id"))
    prior_state_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    next_state_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    supporting_evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("competence_evidence.evidence_id")
    )
    verifier_review_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sentinel_review.review_id")
    )
    commit_status: Mapped[CommitStatus] = mapped_column(pg_enum(CommitStatus, "commit_status"))
    reason: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime] = now_column()


class EscalationItem(Base):
    __tablename__ = "escalation_item"
    __table_args__ = (
        CheckConstraint(
            "source <> 'SENTINEL_ESCALATE' OR review_id IS NOT NULL",
            name="ck_escalation_sentinel_has_review",
        ),
        CheckConstraint(
            "(status = 'RESOLVED') = (resolved_at IS NOT NULL)",
            name="ck_escalation_resolved_has_time",
        ),
    )

    escalation_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    learner_key: Mapped[str] = mapped_column(String(64), ForeignKey("learner.learner_key"))
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("session.session_id"))
    source_turn_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("conversation_turn.turn_id")
    )
    review_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sentinel_review.review_id")
    )
    source: Mapped[EscalationSource] = mapped_column(pg_enum(EscalationSource, "escalation_source"))
    severity: Mapped[EscalationSeverity] = mapped_column(
        pg_enum(EscalationSeverity, "escalation_severity")
    )
    status: Mapped[EscalationStatus] = mapped_column(pg_enum(EscalationStatus, "escalation_status"))
    assigned_to: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = now_column()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_note: Mapped[str | None] = mapped_column(Text)
