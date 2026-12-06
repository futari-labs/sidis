"""Issue 17 and 22: the database enforces what the models declare, and rules.py agrees with it."""

import importlib.util
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import DBAPIError
from tools.live import dbenv

from sidis.db.models import CompetenceEvidence, LearnerChunkState
from sidis.db.models.learner_tables import INDEPENDENT_MEANS_UNASSISTED, WHITESPACE
from tests.conftest import TEST_DB

SESSION_ID = "00000000-0000-0000-0000-000000000001"
AUDIT_ID = "00000000-0000-0000-0000-0000000000a1"


@contextmanager
def scratch_database(label: str) -> Iterator[tuple[str, Config]]:
    name = f"sidis_{label}_{dbenv.worktree_name()}"
    dbenv.create_database(name)
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = dbenv.database_url(name)
    try:
        yield name, Config(str(dbenv.ROOT / "alembic.ini"))
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        dbenv.drop_database(name)


def migration(file: str):
    path = Path(dbenv.ROOT / "alembic" / "versions" / file)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_session_learner_key_is_not_null(database_url: str) -> None:
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        with pytest.raises(psycopg.errors.NotNullViolation, match="learner_key"):
            conn.execute("INSERT INTO session (session_id) VALUES (gen_random_uuid())")


def test_identity_map_learner_key_is_not_null(database_url: str) -> None:
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        with pytest.raises(psycopg.errors.NotNullViolation, match="learner_key"):
            conn.execute("INSERT INTO identity.identity_map (telegram_user_id) VALUES (900000001)")


def test_a_telegram_id_is_never_generated(database_url: str) -> None:
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        conn.execute(
            "INSERT INTO learner (learner_key) VALUES ('syn_hygiene') ON CONFLICT DO NOTHING"
        )
        with pytest.raises(psycopg.errors.NotNullViolation, match="telegram_user_id"):
            conn.execute("INSERT INTO identity.identity_map (learner_key) VALUES ('syn_hygiene')")
        conn.rollback()
        default = conn.execute(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_schema = 'identity' AND table_name = 'identity_map' "
            "AND column_name = 'telegram_user_id'"
        ).fetchone()
        assert default == (None,)


@pytest.mark.parametrize(
    ("insert", "column"),
    [
        (f"INSERT INTO session (session_id) VALUES ('{SESSION_ID}')", "public.session.learner_key"),
        (
            "INSERT INTO identity.identity_map (telegram_user_id) VALUES (900000002)",
            "identity.identity_map.learner_key",
        ),
    ],
)
def test_the_not_null_migration_stops_on_existing_null_rows_and_changes_nothing(
    insert: str, column: str
) -> None:
    with scratch_database("nullrows") as (name, cfg):
        command.upgrade(cfg, "0007")
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            conn.execute(insert)
        with pytest.raises(DBAPIError) as stopped:
            command.upgrade(cfg, "0008")
        assert f"0008 cannot set {column} NOT NULL: 1 row(s) have NULL" in str(stopped.value)
        with psycopg.connect(f"dbname={name}") as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0007",)
            nullable = conn.execute(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_name = %s AND column_name = 'learner_key' AND table_schema = %s",
                (column.split(".")[1], column.split(".")[0]),
            ).fetchone()
            assert nullable == ("YES",)


def test_0008_and_0009_round_trip_with_data_in_place() -> None:
    with scratch_database("hygiene_rt") as (name, cfg):
        command.upgrade(cfg, "head")
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            conn.execute("INSERT INTO learner (learner_key) VALUES ('syn_rt')")
            conn.execute("INSERT INTO identity.identity_map VALUES (900000003, 'syn_rt')")
        command.downgrade(cfg, "0007")
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            conn.execute("INSERT INTO session (session_id) VALUES (gen_random_uuid())")
            conn.execute("DELETE FROM session WHERE learner_key IS NULL")
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")


def test_audit_reason_made_only_of_tabs_or_newlines_is_rejected_by_the_database(
    database_url: str,
) -> None:
    for blank in ("\t", "\n", " \t\r\n\x0b\x0c ", " ", "　"):
        with psycopg.connect(f"dbname={TEST_DB}") as conn:
            with pytest.raises(psycopg.errors.CheckViolation, match="ck_audit_reason_not_blank"):
                conn.execute(
                    "INSERT INTO state_transition_audit "
                    "(transition_id, learner_key, chunk_id, prior_state_json, next_state_json, "
                    "commit_status, reason) VALUES (%s, 'x', 'y', '{}', '{}', 'REJECTED', %s)",
                    (AUDIT_ID, blank),
                )


def test_the_database_and_str_strip_call_the_same_characters_blank(database_url: str) -> None:
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        (expression,) = conn.execute(
            "SELECT pg_get_expr(conbin, conrelid) FROM pg_constraint "
            "WHERE conname = 'ck_audit_reason_not_blank'"
        ).fetchone()
        one_character = re.sub(r"\breason\b", "chr(cp)", expression)
        rows = conn.execute(
            "SELECT cp FROM generate_series(1, 1114111) AS cp "
            f"WHERE cp NOT BETWEEN 55296 AND 57343 AND NOT ({one_character})"
        ).fetchall()
    blank_in_database = {cp for (cp,) in rows}
    blank_in_python = {
        cp for cp in range(1, 0x110000) if not 0xD800 <= cp <= 0xDFFF and not chr(cp).strip()
    }
    assert blank_in_database == blank_in_python


def test_the_model_and_the_migration_name_the_same_whitespace() -> None:
    assert migration("0009_audit_reason_whitespace.py").WHITESPACE == WHITESPACE


def test_chunk_state_version_has_the_server_default_the_migration_gives_it() -> None:
    default = LearnerChunkState.__table__.c.version.server_default
    assert default is not None
    assert default.arg == "1"


def test_the_model_and_the_migration_use_the_same_independent_performance_expression() -> None:
    constraint = {c.name: c for c in CompetenceEvidence.__table__.constraints}[
        "ck_evidence_independent_means_unassisted"
    ]
    migrated = migration("0010_independent_means_unassisted.py")
    assert str(constraint.sqltext) == migrated.EXPRESSION == INDEPENDENT_MEANS_UNASSISTED
    assert constraint.name == migrated.NAME


def seed_evidence(conn: psycopg.Connection, assistance: str) -> None:
    conn.execute("INSERT INTO learner (learner_key) VALUES ('syn_ip') ON CONFLICT DO NOTHING")
    conn.execute(
        "INSERT INTO learning_chunk (chunk_id, objective_id, rubric_version, rubric_criteria_json, "
        "sequence_no, approved_resource_refs) VALUES ('c_ip', 'o', 'syn', '{}', 1, '[]') "
        "ON CONFLICT DO NOTHING"
    )
    conn.execute(
        "INSERT INTO session (session_id, learner_key) VALUES (%s, 'syn_ip') "
        "ON CONFLICT DO NOTHING",
        (SESSION_ID,),
    )
    conn.execute(
        "INSERT INTO conversation_turn (turn_id, session_id, chunk_id, role, turn_status, "
        "turn_category, pedagogically_relevant, content_ref) VALUES "
        "(%s, %s, 'c_ip', 'LEARNER', 'DELIVERED', 'INSTRUCTIONAL_GUIDANCE', false, 'r') "
        "ON CONFLICT DO NOTHING",
        (AUDIT_ID, SESSION_ID),
    )
    conn.execute(
        "INSERT INTO competence_evidence (evidence_id, learner_key, chunk_id, source_turn_id, "
        "evidence_phase, rubric_version, competence_level, competence_status, "
        "independent_performance, assistance_level, criterion_results_json) VALUES "
        "(gen_random_uuid(), 'syn_ip', 'c_ip', %s, 'EVALUATION', 'syn', 2, 'EVALUATED', "
        "true, %s, '{}')",
        (AUDIT_ID, assistance),
    )


def constraint_names(name: str) -> set[str]:
    with psycopg.connect(f"dbname={name}") as conn:
        rows = conn.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'competence_evidence'::regclass"
        ).fetchall()
    return {r[0] for r in rows}


def test_0010_stops_on_a_violating_row_and_changes_nothing() -> None:
    with scratch_database("indep_rows") as (name, cfg):
        command.upgrade(cfg, "0009")
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            seed_evidence(conn, "NONE")
            seed_evidence(conn, "MODERATE")
            seed_evidence(conn, "HIGH")
        with pytest.raises(DBAPIError) as stopped:
            command.upgrade(cfg, "0010")
        assert "0010 cannot add ck_evidence_independent_means_unassisted: 2 row(s)" in str(
            stopped.value
        )
        with psycopg.connect(f"dbname={name}") as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0009",)
            assert conn.execute("SELECT count(*) FROM competence_evidence").fetchone() == (3,)
        assert "ck_evidence_independent_means_unassisted" not in constraint_names(name)


def test_0010_upgrades_downgrades_and_upgrades_again() -> None:
    with scratch_database("indep_rt") as (name, cfg):
        command.upgrade(cfg, "0009")
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            seed_evidence(conn, "NONE")
        command.upgrade(cfg, "0010")
        assert "ck_evidence_independent_means_unassisted" in constraint_names(name)
        command.downgrade(cfg, "0009")
        assert "ck_evidence_independent_means_unassisted" not in constraint_names(name)
        command.upgrade(cfg, "0010")
        assert "ck_evidence_independent_means_unassisted" in constraint_names(name)
        with psycopg.connect(f"dbname={name}") as conn:
            with pytest.raises(psycopg.errors.CheckViolation, match="independent_means"):
                seed_evidence(conn, "LOW")
