"""Learner, LearningChunk, Session, ConversationTurn, SentinelReview, IdentityMap, raw text.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

ENUMS = {
    "turn_role": ("LEARNER", "TEACHER", "SYSTEM"),
    "turn_status": ("DRAFT", "DELIVERED", "REJECTED"),
    "turn_category": (
        "DIAGNOSTIC",
        "INSTRUCTIONAL_GUIDANCE",
        "EVALUATION",
        "SOCIAL_RAPPORT",
        "ADMIN",
        "TECHNICAL",
        "SECURITY",
    ),
    "review_verdict": ("APPROVE", "REVISE", "ESCALATE", "FALLBACK"),
}


def enum(name: str) -> postgresql.ENUM:
    return postgresql.ENUM(*ENUMS[name], name=name, create_type=False)


def upgrade() -> None:
    for schema in ("identity", "raw", "langgraph"):
        op.execute(f"CREATE SCHEMA {schema}")
    for name, values in ENUMS.items():
        postgresql.ENUM(*values, name=name).create(op.get_bind())

    now = sa.text("now()")
    op.create_table(
        "learner",
        sa.Column("learner_key", sa.String(64), primary_key=True),
        sa.Column("voluntary_interest", sa.String(120)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
    )
    op.create_table(
        "identity_map",
        sa.Column("telegram_user_id", sa.BigInteger, primary_key=True),
        sa.Column("learner_key", sa.String(64), sa.ForeignKey("learner.learner_key"), unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        schema="identity",
    )
    op.create_table(
        "learning_chunk",
        sa.Column("chunk_id", sa.String(80), primary_key=True),
        sa.Column("objective_id", sa.String(80), nullable=False),
        sa.Column("rubric_version", sa.String(20), nullable=False),
        sa.Column("rubric_criteria_json", sa.JSON, nullable=False),
        sa.Column("sequence_no", sa.Integer, nullable=False),
        sa.Column("approved_resource_refs", sa.JSON, nullable=False),
    )
    op.create_table(
        "session",
        sa.Column("session_id", sa.Uuid, primary_key=True),
        sa.Column("learner_key", sa.String(64), sa.ForeignKey("learner.learner_key")),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "uq_session_one_open_per_learner",
        "session",
        ["learner_key"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_table(
        "conversation_turn",
        sa.Column("turn_id", sa.Uuid, primary_key=True),
        sa.Column("session_id", sa.Uuid, sa.ForeignKey("session.session_id"), nullable=False),
        sa.Column("chunk_id", sa.String(80), sa.ForeignKey("learning_chunk.chunk_id")),
        sa.Column("role", enum("turn_role"), nullable=False),
        sa.Column("turn_status", enum("turn_status"), nullable=False),
        sa.Column("turn_category", enum("turn_category"), nullable=False),
        sa.Column("guidance_strategy", sa.String(60)),
        sa.Column("pedagogically_relevant", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("content_ref", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
    )
    op.create_table(
        "sentinel_review",
        sa.Column("review_id", sa.Uuid, primary_key=True),
        sa.Column("proposed_turn_id", sa.Uuid, sa.ForeignKey("conversation_turn.turn_id")),
        sa.Column("revision_number", sa.SmallInteger, nullable=False),
        sa.Column("verdict", enum("review_verdict"), nullable=False),
        sa.Column("rule_ids_json", sa.JSON, nullable=False),
        sa.Column("evidence_refs_json", sa.JSON, nullable=False),
        sa.Column("revision_reason", sa.Text),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
    )
    op.create_table(
        "turn_text",
        sa.Column("turn_id", sa.Uuid, sa.ForeignKey("conversation_turn.turn_id"), primary_key=True),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        schema="raw",
    )


def downgrade() -> None:
    op.drop_table("turn_text", schema="raw")
    op.drop_table("sentinel_review")
    op.drop_table("conversation_turn")
    op.drop_index("uq_session_one_open_per_learner", table_name="session")
    op.drop_table("session")
    op.drop_table("learning_chunk")
    op.drop_table("identity_map", schema="identity")
    op.drop_table("learner")
    for name in ENUMS:
        postgresql.ENUM(name=name).drop(op.get_bind())
    for schema in ("langgraph", "raw", "identity"):
        op.execute(f"DROP SCHEMA {schema} CASCADE")
