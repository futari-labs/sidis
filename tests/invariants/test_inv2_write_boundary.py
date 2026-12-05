"""Invariant 2: only `commit` writes learner state, only enrolment writes the enrolment tables.

Postgres refuses the write, not the application code.
"""

import ast
from collections.abc import Callable
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.session import Role
from tests.conftest import TEST_DB

INSUFFICIENT_PRIVILEGE = "42501"
SRC = Path(__file__).resolve().parents[2] / "src" / "sidis"

LEARNER_TABLES = (
    "learner",
    "learning_chunk",
    "session",
    "conversation_turn",
    "sentinel_review",
    "consent_record",
    "competence_evidence",
    "learner_chunk_state",
    "affective_cue",
    "state_transition_audit",
    "escalation_item",
)
ALL_TABLES = (*LEARNER_TABLES, "raw.turn_text", "identity.identity_map")
APPEND_ONLY = ("state_transition_audit", "competence_evidence", "affective_cue")
COMMIT_WRITES = (
    "session",
    "conversation_turn",
    "sentinel_review",
    "learner_chunk_state",
    "escalation_item",
    "raw.turn_text",
    *APPEND_ONLY,
)
WRITES = ("INSERT INTO {t} DEFAULT VALUES", "DELETE FROM {t}", "TRUNCATE {t}")

Sessions = Callable[[Role], async_sessionmaker]


async def refused(sessions: async_sessionmaker, sql: str) -> None:
    with pytest.raises(DBAPIError) as raised:
        async with sessions.begin() as session:
            await session.execute(text(sql))
    assert getattr(raised.value.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE


def first_column(table: str) -> str:
    schema, _, name = table.rpartition(".")
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        row = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position LIMIT 1",
            (schema or "public", name),
        ).fetchone()
    assert row is not None
    return row[0]


@pytest.mark.parametrize("table", ALL_TABLES)
@pytest.mark.parametrize("statement", WRITES)
async def test_the_tutor_role_cannot_write_any_table(
    role_sessions: Sessions, table: str, statement: str
) -> None:
    await refused(role_sessions(Role.TUTOR), statement.format(t=table))


@pytest.mark.parametrize("table", ALL_TABLES)
async def test_the_tutor_role_cannot_update_any_table(role_sessions: Sessions, table: str) -> None:
    column = first_column(table)
    await refused(role_sessions(Role.TUTOR), f"UPDATE {table} SET {column} = {column}")


@pytest.mark.parametrize("table", APPEND_ONLY)
async def test_update_and_delete_through_the_commit_engine_raise_on_append_only_tables(
    role_sessions: Sessions, table: str
) -> None:
    commit = role_sessions(Role.COMMIT)
    column = first_column(table)
    await refused(commit, f"UPDATE {table} SET {column} = {column}")
    await refused(commit, f"DELETE FROM {table}")
    await refused(commit, f"TRUNCATE {table}")


@pytest.mark.parametrize("table", ("learner", "consent_record", "identity.identity_map"))
async def test_the_commit_role_cannot_write_the_enrolment_tables(
    role_sessions: Sessions, table: str
) -> None:
    commit = role_sessions(Role.COMMIT)
    await refused(commit, f"INSERT INTO {table} DEFAULT VALUES")
    await refused(commit, f"DELETE FROM {table}")


@pytest.mark.parametrize("table", COMMIT_WRITES)
async def test_the_enrol_role_cannot_write_what_commit_writes(
    role_sessions: Sessions, table: str
) -> None:
    enrol = role_sessions(Role.ENROL)
    await refused(enrol, f"INSERT INTO {table} DEFAULT VALUES")
    await refused(enrol, f"DELETE FROM {table}")


@pytest.mark.parametrize("table", ALL_TABLES)
async def test_the_examiner_role_has_no_access_to_learner_tables(
    role_sessions: Sessions, table: str
) -> None:
    await refused(role_sessions(Role.EXAMINER), f"SELECT * FROM {table}")


def names_used(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.alias):
            found.add(node.name)
        elif isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
    return found


def users_of(name: str, root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*.py") if name in names_used(path)}


def test_only_commit_py_imports_the_commit_engine() -> None:
    assert users_of("commit_engine", SRC) == {"graph/commit.py"}


def test_only_enrol_py_imports_the_enrol_engine() -> None:
    assert users_of("enrol_engine", SRC) == {"admin/enrol.py"}


def test_the_scan_sees_a_seeded_import_of_the_commit_engine(tmp_path: Path) -> None:
    (tmp_path / "teacher").mkdir()
    (tmp_path / "teacher" / "bad.py").write_text("from sidis.db.session import commit_engine\n")
    assert users_of("commit_engine", tmp_path) == {"teacher/bad.py"}
