"""Postgres enforces the rows that section 6 lets a single row decide."""

import os
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from tools.live import dbenv

from sidis.db.models import (
    AffectiveCue,
    AssistanceLevel,
    Base,
    CommitStatus,
    CompetenceEvidence,
    CompetenceStatus,
    ConsentRecord,
    ConsentType,
    ConversationTurn,
    CueType,
    EscalationItem,
    EscalationSeverity,
    EscalationSource,
    EscalationStatus,
    EvidenceBasis,
    EvidencePhase,
    InstructionalState,
    Learner,
    LearnerChunkState,
    LearnerState,
    LearningChunk,
    ScaffoldingIntensity,
    ScaffoldingNeedType,
    SentinelReview,
    Session,
    StateTransitionAudit,
    TurnCategory,
    TurnRole,
    TurnStatus,
    Verdict,
)
from sidis.db.models.records import CompetenceEvidenceData
from sidis.db.rules import check_evidence

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
LEARNER = "syn_schema"
CHUNK = "c1"
NEW_TABLES = {
    "consent_record",
    "learner_chunk_state",
    "competence_evidence",
    "affective_cue",
    "state_transition_audit",
    "escalation_item",
}


class Ids:
    session = uuid.uuid4()
    turn = uuid.uuid4()
    review = uuid.uuid4()
    evidence = uuid.uuid4()


def turn(**overrides: Any) -> ConversationTurn:
    fields: dict[str, Any] = {
        "turn_id": uuid.uuid4(),
        "session_id": Ids.session,
        "chunk_id": CHUNK,
        "role": TurnRole.TEACHER,
        "turn_status": TurnStatus.DELIVERED,
        "turn_category": TurnCategory.INSTRUCTIONAL_GUIDANCE,
        "pedagogically_relevant": False,
        "content_ref": "ref",
    }
    return ConversationTurn(**(fields | overrides))


def review(**overrides: Any) -> SentinelReview:
    fields: dict[str, Any] = {
        "review_id": uuid.uuid4(),
        "proposed_turn_id": Ids.turn,
        "revision_number": 0,
        "verdict": Verdict.APPROVE,
        "rule_ids_json": [],
        "evidence_refs_json": [],
    }
    return SentinelReview(**(fields | overrides))


def consent(**overrides: Any) -> ConsentRecord:
    fields: dict[str, Any] = {
        "consent_id": uuid.uuid4(),
        "learner_key": LEARNER,
        "consent_type": ConsentType.LEARNER,
        "consent_version": "v1",
        "given_at": NOW,
        "recorded_by": "researcher",
    }
    return ConsentRecord(**(fields | overrides))


def evidence(**overrides: Any) -> CompetenceEvidence:
    fields: dict[str, Any] = {
        "evidence_id": uuid.uuid4(),
        "learner_key": LEARNER,
        "chunk_id": CHUNK,
        "source_turn_id": Ids.turn,
        "evidence_phase": EvidencePhase.EVALUATION,
        "rubric_version": "syn",
        "competence_level": 2,
        "competence_status": CompetenceStatus.EVALUATED,
        "independent_performance": True,
        "assistance_level": AssistanceLevel.NONE,
        "criterion_results_json": {},
    }
    return CompetenceEvidence(**(fields | overrides))


def chunk_state(**overrides: Any) -> LearnerChunkState:
    fields: dict[str, Any] = {
        "learner_key": LEARNER,
        "chunk_id": CHUNK,
        "instructional_state": InstructionalState.IN_PROGRESS,
        "learner_state": LearnerState.PARTIAL,
        "competence_level": 2,
        "competence_status": CompetenceStatus.EVALUATED,
        "evaluation_completed": True,
        "scaffolding_need_type": ScaffoldingNeedType.CONCEPTUAL,
        "scaffolding_intensity": ScaffoldingIntensity.LOW,
        "last_evidence_id": Ids.evidence,
    }
    return LearnerChunkState(**(fields | overrides))


def audit(**overrides: Any) -> StateTransitionAudit:
    fields: dict[str, Any] = {
        "transition_id": uuid.uuid4(),
        "learner_key": LEARNER,
        "chunk_id": CHUNK,
        "prior_state_json": {},
        "next_state_json": {},
        "commit_status": CommitStatus.PROPOSED,
        "reason": "teacher proposal",
    }
    return StateTransitionAudit(**(fields | overrides))


def escalation(**overrides: Any) -> EscalationItem:
    fields: dict[str, Any] = {
        "escalation_id": uuid.uuid4(),
        "learner_key": LEARNER,
        "source": EscalationSource.DISTRESS,
        "severity": EscalationSeverity.IMMEDIATE,
        "status": EscalationStatus.OPEN,
    }
    return EscalationItem(**(fields | overrides))


def cue(**overrides: Any) -> AffectiveCue:
    fields: dict[str, Any] = {
        "cue_id": uuid.uuid4(),
        "session_id": Ids.session,
        "source_turn_id": Ids.turn,
        "cue_type": CueType.UNCERTAINTY,
        "evidence_basis": EvidenceBasis.EXPLICIT_LEARNER_STATEMENT,
        "expires_at": NOW,
    }
    return AffectiveCue(**(fields | overrides))


@pytest.fixture
async def seeded(sessions: async_sessionmaker) -> async_sessionmaker:
    async with sessions.begin() as db:
        db.add(Learner(learner_key=LEARNER))
        db.add(
            LearningChunk(
                chunk_id=CHUNK,
                objective_id="o1",
                rubric_version="syn",
                rubric_criteria_json={},
                sequence_no=1,
                approved_resource_refs=[],
            )
        )
        db.add(Session(session_id=Ids.session, learner_key=LEARNER))
        await db.flush()
        db.add(turn(turn_id=Ids.turn, role=TurnRole.LEARNER))
        await db.flush()
        db.add(review(review_id=Ids.review))
        db.add(evidence(evidence_id=Ids.evidence))
    return sessions


async def insert(sessions: async_sessionmaker, row: Any) -> None:
    async with sessions.begin() as db:
        db.add(row)


async def rejected_by(sessions: async_sessionmaker, row: Any) -> str:
    with pytest.raises(IntegrityError) as caught:
        await insert(sessions, row)
    return caught.value.orig.diag.constraint_name


GOOD_ROWS: list[Callable[[], Any]] = [
    lambda: turn(pedagogically_relevant=True),
    lambda: review(revision_number=2),
    lambda: consent(withdrawn_at=NOW + timedelta(days=1)),
    lambda: evidence(),
    lambda: evidence(competence_status=CompetenceStatus.NOT_ASSESSED, competence_level=None),
    lambda: chunk_state(),
    lambda: chunk_state(
        competence_status=CompetenceStatus.NOT_ASSESSED,
        competence_level=None,
        evaluation_completed=False,
        last_evidence_id=None,
    ),
    lambda: chunk_state(learner_state=LearnerState.DEMONSTRATED),
    lambda: evidence(independent_performance=False, assistance_level=AssistanceLevel.HIGH),
    lambda: cue(),
    lambda: audit(),
    lambda: escalation(),
    lambda: escalation(
        source=EscalationSource.SENTINEL_ESCALATE,
        review_id=Ids.review,
        status=EscalationStatus.RESOLVED,
        resolved_at=NOW,
    ),
]

BAD_ROWS: list[tuple[str, Callable[[], Any]]] = [
    (
        "ck_turn_relevant_only_if_delivered",
        lambda: turn(turn_status=TurnStatus.REJECTED, pedagogically_relevant=True),
    ),
    (
        "ck_turn_relevant_only_if_delivered",
        lambda: turn(turn_status=TurnStatus.DRAFT, pedagogically_relevant=True),
    ),
    (
        "ck_turn_relevant_only_if_instructional",
        lambda: turn(turn_category=TurnCategory.SOCIAL_RAPPORT, pedagogically_relevant=True),
    ),
    ("ck_review_revision_within_limit", lambda: review(revision_number=3)),
    ("ck_review_revision_within_limit", lambda: review(revision_number=-1)),
    (
        "ck_consent_withdrawn_after_given",
        lambda: consent(withdrawn_at=NOW - timedelta(days=1)),
    ),
    ("ck_evidence_level_range", lambda: evidence(competence_level=4)),
    (
        "ck_evidence_not_assessed_has_no_level",
        lambda: evidence(competence_status=CompetenceStatus.NOT_ASSESSED, competence_level=0),
    ),
    *(
        (
            "ck_evidence_independent_means_unassisted",
            lambda level=level: evidence(independent_performance=True, assistance_level=level),
        )
        for level in AssistanceLevel
        if level is not AssistanceLevel.NONE
    ),
    ("ck_state_level_range", lambda: chunk_state(competence_level=4)),
    (
        "ck_state_not_assessed_is_blank",
        lambda: chunk_state(competence_status=CompetenceStatus.NOT_ASSESSED, last_evidence_id=None),
    ),
    (
        "ck_state_not_assessed_is_blank",
        lambda: chunk_state(
            competence_status=CompetenceStatus.NOT_ASSESSED,
            competence_level=None,
            evaluation_completed=True,
            last_evidence_id=None,
        ),
    ),
    (
        "ck_state_demonstrated_has_evaluated_evidence",
        lambda: chunk_state(learner_state=LearnerState.DEMONSTRATED, last_evidence_id=None),
    ),
    (
        "ck_state_demonstrated_has_evaluated_evidence",
        lambda: chunk_state(
            learner_state=LearnerState.DEMONSTRATED,
            competence_status=CompetenceStatus.PROVISIONAL,
        ),
    ),
    (
        "ck_state_demonstrated_has_evaluated_evidence",
        lambda: chunk_state(learner_state=LearnerState.DEMONSTRATED, competence_level=None),
    ),
    ("ck_state_version_positive", lambda: chunk_state(version=0)),
    ("ck_audit_reason_not_blank", lambda: audit(reason="   ")),
    (
        "ck_escalation_sentinel_has_review",
        lambda: escalation(source=EscalationSource.SENTINEL_ESCALATE),
    ),
    (
        "ck_escalation_resolved_has_time",
        lambda: escalation(status=EscalationStatus.RESOLVED),
    ),
    (
        "ck_escalation_resolved_has_time",
        lambda: escalation(status=EscalationStatus.OPEN, resolved_at=NOW),
    ),
]


@pytest.mark.parametrize("make", GOOD_ROWS)
async def test_good_row_is_accepted(seeded: async_sessionmaker, make: Callable[[], Any]) -> None:
    await insert(seeded, make())


@pytest.mark.parametrize(("constraint", "make"), BAD_ROWS)
async def test_bad_row_is_rejected_by_its_constraint(
    seeded: async_sessionmaker, constraint: str, make: Callable[[], Any]
) -> None:
    assert await rejected_by(seeded, make()) == constraint


@pytest.mark.parametrize("assistance", list(AssistanceLevel))
@pytest.mark.parametrize("independent", [True, False])
async def test_rules_and_database_agree_on_independent_performance(
    seeded: async_sessionmaker, independent: bool, assistance: AssistanceLevel
) -> None:
    row = evidence(independent_performance=independent, assistance_level=assistance)
    data = CompetenceEvidenceData(
        evidence_id=row.evidence_id,
        learner_key=row.learner_key,
        chunk_id=row.chunk_id,
        competence_level=row.competence_level,
        competence_status=row.competence_status,
        independent_performance=independent,
        assistance_level=assistance,
    )
    try:
        await insert(seeded, row)
        accepted = True
    except IntegrityError as error:
        assert error.orig.diag.constraint_name == "ck_evidence_independent_means_unassisted"
        accepted = False
    assert accepted == (check_evidence(data) == [])
    assert accepted == (not independent or assistance is AssistanceLevel.NONE)


async def test_only_one_state_row_per_learner_and_chunk(seeded: async_sessionmaker) -> None:
    await insert(seeded, chunk_state())
    with pytest.raises(IntegrityError):
        await insert(seeded, chunk_state())


async def test_enum_values_outside_the_spec_are_rejected(database_url: str) -> None:
    with psycopg.connect(f"dbname=sidis_test_{dbenv.worktree_name()}") as conn:
        for enum, bad in [
            ("competence_status", "INSUFFICIENT_EVIDENCE"),
            ("commit_status", "DONE"),
            ("consent_type", "PARENT"),
        ]:
            with pytest.raises(psycopg.errors.InvalidTextRepresentation):
                conn.execute(f"SELECT '{bad}'::{enum}")
            conn.rollback()


def telegram_like_columns(inspector: Any) -> list[str]:
    found = []
    for schema in inspector.get_schema_names():
        if schema == "identity":
            continue
        for table in inspector.get_table_names(schema=schema):
            for column in inspector.get_columns(table, schema=schema):
                name = column["name"].lower()
                bigint = type(column["type"]).__name__ in {"BIGINT", "BigInteger"}
                if bigint or re.search(r"telegram|tg_|chat_id|user_id", name):
                    found.append(f"{schema}.{table}.{name}")
    return found


def test_no_column_outside_identity_looks_like_a_telegram_id(database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        assert NEW_TABLES <= set(inspector.get_table_names())
        assert telegram_like_columns(inspector) == []
        assert "telegram_user_id" in {
            c["name"] for c in inspector.get_columns("identity_map", schema="identity")
        }
    finally:
        engine.dispose()


def test_the_telegram_scan_would_catch_a_planted_column(database_url: str) -> None:
    name = f"sidis_plant_{dbenv.worktree_name()}"
    dbenv.create_database(name)
    try:
        dbenv.migrate(name)
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            conn.execute("ALTER TABLE affective_cue ADD COLUMN tg_user bigint")
        engine = create_engine(dbenv.database_url(name))
        try:
            assert telegram_like_columns(inspect(engine)) == ["public.affective_cue.tg_user"]
        finally:
            engine.dispose()
    finally:
        dbenv.drop_database(name)


def alembic_on(name: str) -> Config:
    os.environ["DATABASE_URL"] = dbenv.database_url(name)
    return Config(str(dbenv.ROOT / "alembic.ini"))


def table_names(name: str) -> set[str]:
    with psycopg.connect(f"dbname={name}") as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname IN ('public', 'identity', 'raw')"
        ).fetchall()
    return {r[0] for r in rows}


def test_upgrade_downgrade_upgrade_runs_clean_on_an_empty_database() -> None:
    name = f"sidis_roundtrip_{dbenv.worktree_name()}"
    dbenv.create_database(name)
    previous = os.environ.get("DATABASE_URL")
    try:
        cfg = alembic_on(name)
        command.upgrade(cfg, "head")
        assert NEW_TABLES <= table_names(name)
        command.downgrade(cfg, "base")
        assert table_names(name) <= {"alembic_version"}
        with psycopg.connect(f"dbname={name}") as conn:
            enums = conn.execute("SELECT count(*) FROM pg_type WHERE typtype = 'e'").fetchone()
        assert enums == (0,)
        command.upgrade(cfg, "head")
        assert NEW_TABLES <= table_names(name)
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        dbenv.drop_database(name)


def test_downgrade_to_0001_keeps_the_slice_tables() -> None:
    name = f"sidis_down1_{dbenv.worktree_name()}"
    dbenv.create_database(name)
    previous = os.environ.get("DATABASE_URL")
    try:
        cfg = alembic_on(name)
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "0001")
        tables = table_names(name)
        assert not NEW_TABLES & tables
        assert {"conversation_turn", "sentinel_review", "identity_map"} <= tables
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        dbenv.drop_database(name)


def all_but_checkpointer(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    schema = obj.schema if type_ == "table" else obj.table.schema
    return schema != "langgraph"


def test_every_model_table_matches_the_migrated_database(database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        for table in Base.metadata.tables.values():
            assert inspector.has_table(table.name, schema=table.schema), table.fullname
        with engine.connect() as conn:
            context = MigrationContext.configure(
                conn,
                opts={
                    "include_schemas": True,
                    "include_object": all_but_checkpointer,
                    "compare_type": True,
                    "compare_server_default": True,
                },
            )
            assert compare_metadata(context, Base.metadata) == []
    finally:
        engine.dispose()
