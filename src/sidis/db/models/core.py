import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import Uuid


class TurnRole(StrEnum):
    LEARNER = "LEARNER"
    TEACHER = "TEACHER"
    SYSTEM = "SYSTEM"


class TurnStatus(StrEnum):
    DRAFT = "DRAFT"
    DELIVERED = "DELIVERED"
    REJECTED = "REJECTED"
    UNDELIVERED = "UNDELIVERED"


class TurnCategory(StrEnum):
    DIAGNOSTIC = "DIAGNOSTIC"
    INSTRUCTIONAL_GUIDANCE = "INSTRUCTIONAL_GUIDANCE"
    EVALUATION = "EVALUATION"
    SOCIAL_RAPPORT = "SOCIAL_RAPPORT"
    ADMIN = "ADMIN"
    TECHNICAL = "TECHNICAL"
    SECURITY = "SECURITY"


class Verdict(StrEnum):
    APPROVE = "APPROVE"
    REVISE = "REVISE"
    ESCALATE = "ESCALATE"
    FALLBACK = "FALLBACK"


def pg_enum(enum_cls: type[StrEnum], name: str) -> Enum:
    return Enum(enum_cls, name=name, create_type=False)


class Base(DeclarativeBase):
    pass


class Learner(Base):
    __tablename__ = "learner"

    learner_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    voluntary_interest: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IdentityMap(Base):
    __tablename__ = "identity_map"
    __table_args__ = {"schema": "identity"}

    telegram_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    learner_key: Mapped[str] = mapped_column(
        String(64), ForeignKey("learner.learner_key"), unique=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LearningChunk(Base):
    __tablename__ = "learning_chunk"

    chunk_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    objective_id: Mapped[str] = mapped_column(String(80))
    rubric_version: Mapped[str] = mapped_column(String(20))
    rubric_criteria_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    sequence_no: Mapped[int] = mapped_column(Integer)
    approved_resource_refs: Mapped[list[Any]] = mapped_column(JSON)


class Session(Base):
    __tablename__ = "session"
    __table_args__ = (
        Index(
            "uq_session_one_open_per_learner",
            "learner_key",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    learner_key: Mapped[str] = mapped_column(String(64), ForeignKey("learner.learner_key"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


NONINSTRUCTIONAL_CATEGORIES = frozenset(
    {
        TurnCategory.SOCIAL_RAPPORT,
        TurnCategory.ADMIN,
        TurnCategory.TECHNICAL,
        TurnCategory.SECURITY,
    }
)
_NONINSTRUCTIONAL_SQL = ", ".join(f"'{c}'" for c in sorted(NONINSTRUCTIONAL_CATEGORIES))


class ConversationTurn(Base):
    __tablename__ = "conversation_turn"
    __table_args__ = (
        CheckConstraint(
            "NOT pedagogically_relevant OR turn_status = 'DELIVERED'",
            name="ck_turn_relevant_only_if_delivered",
        ),
        CheckConstraint(
            f"NOT pedagogically_relevant OR turn_category NOT IN ({_NONINSTRUCTIONAL_SQL})",
            name="ck_turn_relevant_only_if_instructional",
        ),
    )

    turn_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    session_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("session.session_id"))
    chunk_id: Mapped[str | None] = mapped_column(String(80), ForeignKey("learning_chunk.chunk_id"))
    role: Mapped[TurnRole] = mapped_column(pg_enum(TurnRole, "turn_role"))
    turn_status: Mapped[TurnStatus] = mapped_column(pg_enum(TurnStatus, "turn_status"))
    turn_category: Mapped[TurnCategory] = mapped_column(pg_enum(TurnCategory, "turn_category"))
    guidance_strategy: Mapped[str | None] = mapped_column(String(60))
    pedagogically_relevant: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    content_ref: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


REVISION_LIMIT = 2


class SentinelReview(Base):
    __tablename__ = "sentinel_review"
    __table_args__ = (
        CheckConstraint(
            f"revision_number BETWEEN 0 AND {REVISION_LIMIT}",
            name="ck_review_revision_within_limit",
        ),
    )

    review_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    proposed_turn_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("conversation_turn.turn_id")
    )
    revision_number: Mapped[int] = mapped_column(SmallInteger)
    verdict: Mapped[Verdict] = mapped_column(pg_enum(Verdict, "review_verdict"))
    rule_ids_json: Mapped[list[Any]] = mapped_column(JSON)
    evidence_refs_json: Mapped[list[Any]] = mapped_column(JSON)
    revision_reason: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class TurnText(Base):
    __tablename__ = "turn_text"
    __table_args__ = {"schema": "raw"}

    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("conversation_turn.turn_id"), primary_key=True
    )
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
