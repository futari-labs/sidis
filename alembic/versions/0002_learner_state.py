"""ConsentRecord, LearnerChunkState, CompetenceEvidence, AffectiveCue, StateTransitionAudit,
EscalationItem, and the row-level CHECK constraints for the schema spec section 6.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

ENUMS = {
    "consent_type": ("LEARNER", "GUARDIAN"),
    "instructional_state": ("NOT_STARTED", "IN_PROGRESS", "COMPLETED"),
    "learner_state": ("NOT_DEMONSTRATED", "PARTIAL", "DEMONSTRATED"),
    "competence_status": ("NOT_ASSESSED", "PROVISIONAL", "EVALUATED"),
    "scaffolding_need_type": (
        "PREREQUISITE",
        "CONCEPTUAL",
        "PROCEDURAL",
        "STRATEGIC",
        "NONE",
        "UNKNOWN",
    ),
    "scaffolding_intensity": ("LOW", "MODERATE", "HIGH", "UNKNOWN"),
    "evidence_phase": ("DIAGNOSTIC", "GUIDANCE", "EVALUATION"),
    "assistance_level": ("NONE", "LOW", "MODERATE", "HIGH"),
    "cue_type": ("FRUSTRATION", "UNCERTAINTY", "CONFIDENCE", "OTHER_EXPRESSED"),
    "evidence_basis": ("EXPLICIT_LEARNER_STATEMENT", "CONTEXTUAL_PROVISIONAL"),
    "commit_status": ("PROPOSED", "COMMITTED", "REJECTED"),
    "escalation_source": ("SENTINEL_ESCALATE", "DISTRESS", "ADMIN"),
    "escalation_severity": ("IMMEDIATE", "DIGEST"),
    "escalation_status": ("OPEN", "ACKNOWLEDGED", "RESOLVED"),
}

NONINSTRUCTIONAL = "'ADMIN', 'SECURITY', 'SOCIAL_RAPPORT', 'TECHNICAL'"


def enum(name: str) -> postgresql.ENUM:
    return postgresql.ENUM(*ENUMS[name], name=name, create_type=False)


def upgrade() -> None:
    for name, values in ENUMS.items():
        postgresql.ENUM(*values, name=name).create(op.get_bind())

    now = sa.text("now()")
    ts = sa.DateTime(timezone=True)

    def learner_fk() -> sa.ForeignKey:
        return sa.ForeignKey("learner.learner_key")

    def chunk_fk() -> sa.ForeignKey:
        return sa.ForeignKey("learning_chunk.chunk_id")

    def turn_fk() -> sa.ForeignKey:
        return sa.ForeignKey("conversation_turn.turn_id")

    op.create_check_constraint(
        "ck_turn_relevant_only_if_delivered",
        "conversation_turn",
        "NOT pedagogically_relevant OR turn_status = 'DELIVERED'",
    )
    op.create_check_constraint(
        "ck_turn_relevant_only_if_instructional",
        "conversation_turn",
        f"NOT pedagogically_relevant OR turn_category NOT IN ({NONINSTRUCTIONAL})",
    )
    op.create_check_constraint(
        "ck_review_revision_within_limit",
        "sentinel_review",
        "revision_number BETWEEN 0 AND 2",
    )

    op.create_table(
        "consent_record",
        sa.Column("consent_id", sa.Uuid, primary_key=True),
        sa.Column("learner_key", sa.String(64), learner_fk(), nullable=False),
        sa.Column("consent_type", enum("consent_type"), nullable=False),
        sa.Column("consent_version", sa.String(20), nullable=False),
        sa.Column("given_at", ts, nullable=False),
        sa.Column("withdrawn_at", ts),
        sa.Column("recorded_by", sa.String(80), nullable=False),
        sa.CheckConstraint(
            "withdrawn_at IS NULL OR withdrawn_at >= given_at",
            name="ck_consent_withdrawn_after_given",
        ),
    )
    op.create_table(
        "competence_evidence",
        sa.Column("evidence_id", sa.Uuid, primary_key=True),
        sa.Column("learner_key", sa.String(64), learner_fk(), nullable=False),
        sa.Column("chunk_id", sa.String(80), chunk_fk(), nullable=False),
        sa.Column("source_turn_id", sa.Uuid, turn_fk(), nullable=False),
        sa.Column("evidence_phase", enum("evidence_phase"), nullable=False),
        sa.Column("rubric_version", sa.String(20), nullable=False),
        sa.Column("competence_level", sa.SmallInteger),
        sa.Column("competence_status", enum("competence_status"), nullable=False),
        sa.Column("independent_performance", sa.Boolean, nullable=False),
        sa.Column("assistance_level", enum("assistance_level"), nullable=False),
        sa.Column("criterion_results_json", sa.JSON, nullable=False),
        sa.Column("recorded_at", ts, server_default=now, nullable=False),
        sa.CheckConstraint("competence_level BETWEEN 0 AND 3", name="ck_evidence_level_range"),
        sa.CheckConstraint(
            "competence_status <> 'NOT_ASSESSED' OR competence_level IS NULL",
            name="ck_evidence_not_assessed_has_no_level",
        ),
    )
    op.create_table(
        "learner_chunk_state",
        sa.Column("learner_key", sa.String(64), learner_fk(), primary_key=True),
        sa.Column("chunk_id", sa.String(80), chunk_fk(), primary_key=True),
        sa.Column("instructional_state", enum("instructional_state"), nullable=False),
        sa.Column("learner_state", enum("learner_state"), nullable=False),
        sa.Column("competence_level", sa.SmallInteger),
        sa.Column("competence_status", enum("competence_status"), nullable=False),
        sa.Column("evaluation_completed", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("scaffolding_need_type", enum("scaffolding_need_type"), nullable=False),
        sa.Column("scaffolding_intensity", enum("scaffolding_intensity"), nullable=False),
        sa.Column("last_evidence_id", sa.Uuid, sa.ForeignKey("competence_evidence.evidence_id")),
        sa.Column("updated_at", ts, server_default=now, nullable=False),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.CheckConstraint("competence_level BETWEEN 0 AND 3", name="ck_state_level_range"),
        sa.CheckConstraint(
            "competence_status <> 'NOT_ASSESSED' "
            "OR (competence_level IS NULL AND NOT evaluation_completed)",
            name="ck_state_not_assessed_is_blank",
        ),
        sa.CheckConstraint(
            "learner_state <> 'DEMONSTRATED' OR (competence_status = 'EVALUATED' "
            "AND competence_level IS NOT NULL AND last_evidence_id IS NOT NULL)",
            name="ck_state_demonstrated_has_evaluated_evidence",
        ),
        sa.CheckConstraint("version >= 1", name="ck_state_version_positive"),
    )
    op.create_table(
        "affective_cue",
        sa.Column("cue_id", sa.Uuid, primary_key=True),
        sa.Column("session_id", sa.Uuid, sa.ForeignKey("session.session_id"), nullable=False),
        sa.Column("source_turn_id", sa.Uuid, turn_fk(), nullable=False),
        sa.Column("cue_type", enum("cue_type"), nullable=False),
        sa.Column("evidence_basis", enum("evidence_basis"), nullable=False),
        sa.Column("expires_at", ts, nullable=False),
        sa.Column("recorded_at", ts, server_default=now, nullable=False),
    )
    op.create_table(
        "state_transition_audit",
        sa.Column("transition_id", sa.Uuid, primary_key=True),
        sa.Column("learner_key", sa.String(64), learner_fk(), nullable=False),
        sa.Column("chunk_id", sa.String(80), chunk_fk(), nullable=False),
        sa.Column("prior_state_json", sa.JSON, nullable=False),
        sa.Column("next_state_json", sa.JSON, nullable=False),
        sa.Column(
            "supporting_evidence_id", sa.Uuid, sa.ForeignKey("competence_evidence.evidence_id")
        ),
        sa.Column("verifier_review_id", sa.Uuid, sa.ForeignKey("sentinel_review.review_id")),
        sa.Column("commit_status", enum("commit_status"), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("occurred_at", ts, server_default=now, nullable=False),
        sa.CheckConstraint("length(btrim(reason)) > 0", name="ck_audit_reason_not_blank"),
    )
    op.create_table(
        "escalation_item",
        sa.Column("escalation_id", sa.Uuid, primary_key=True),
        sa.Column("learner_key", sa.String(64), learner_fk(), nullable=False),
        sa.Column("session_id", sa.Uuid, sa.ForeignKey("session.session_id")),
        sa.Column("source_turn_id", sa.Uuid, turn_fk()),
        sa.Column("review_id", sa.Uuid, sa.ForeignKey("sentinel_review.review_id")),
        sa.Column("source", enum("escalation_source"), nullable=False),
        sa.Column("severity", enum("escalation_severity"), nullable=False),
        sa.Column("status", enum("escalation_status"), nullable=False),
        sa.Column("assigned_to", sa.String(80)),
        sa.Column("created_at", ts, server_default=now, nullable=False),
        sa.Column("resolved_at", ts),
        sa.Column("resolution_note", sa.Text),
        sa.CheckConstraint(
            "source <> 'SENTINEL_ESCALATE' OR review_id IS NOT NULL",
            name="ck_escalation_sentinel_has_review",
        ),
        sa.CheckConstraint(
            "(status = 'RESOLVED') = (resolved_at IS NOT NULL)",
            name="ck_escalation_resolved_has_time",
        ),
    )


def downgrade() -> None:
    for table in (
        "escalation_item",
        "state_transition_audit",
        "affective_cue",
        "learner_chunk_state",
        "competence_evidence",
        "consent_record",
    ):
        op.drop_table(table)
    op.drop_constraint("ck_review_revision_within_limit", "sentinel_review")
    op.drop_constraint("ck_turn_relevant_only_if_instructional", "conversation_turn")
    op.drop_constraint("ck_turn_relevant_only_if_delivered", "conversation_turn")
    for name in ENUMS:
        postgresql.ENUM(name=name).drop(op.get_bind())
