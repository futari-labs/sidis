"""Invariant 2: only `commit` writes learner state, only enrolment writes the enrolment tables.

Postgres refuses the write, not the application code.
"""

import ast
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS, enrol_synthetic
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
NO_WRITE_ROLES = (Role.TUTOR, Role.GATEWAY, Role.CHECKPOINT, Role.EXAMINER)
WRITES = ("INSERT INTO {t} DEFAULT VALUES", "DELETE FROM {t}", "TRUNCATE {t}")

Sessions = Callable[[Role], async_sessionmaker]


async def is_refused(sessions: async_sessionmaker, sql: str) -> bool:
    """True only for `insufficient_privilege`. A constraint error is not a refusal."""
    try:
        async with sessions.begin() as session:
            await session.execute(text(sql))
    except DBAPIError as error:
        return getattr(error.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE
    return False


async def refused(sessions: async_sessionmaker, sql: str) -> None:
    assert await is_refused(sessions, sql), f"Postgres allowed: {sql}"


@contextmanager
def widened(grant: str) -> Iterator[psycopg.Connection]:
    """Seed a control: a grant that exists only inside a transaction that is rolled back.

    A test never commits a grant, so the ACLs the next test sees are the ones the migrations set.
    """
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        try:
            conn.execute(grant)  # type: ignore[arg-type]
            yield conn
        finally:
            conn.rollback()


def is_allowed_as(conn: psycopg.Connection, role: Role, sql: str) -> bool:
    """Run `sql` as `role` on the connection that holds the seeded grant, then undo it.

    False only for `insufficient_privilege`. A constraint error means the privilege was there.
    """
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(f"SET LOCAL ROLE {role.value}")  # type: ignore[arg-type]
            conn.execute(sql)  # type: ignore[arg-type]
    except psycopg.Error as error:
        return error.sqlstate != INSUFFICIENT_PRIVILEGE
    return True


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


@pytest.mark.parametrize("role", NO_WRITE_ROLES)
@pytest.mark.parametrize("table", ALL_TABLES)
@pytest.mark.parametrize("statement", WRITES)
async def test_a_read_only_role_cannot_write_any_table(
    role_sessions: Sessions, role: Role, table: str, statement: str
) -> None:
    await refused(role_sessions(role), statement.format(t=table))


@pytest.mark.parametrize("role", NO_WRITE_ROLES)
@pytest.mark.parametrize("table", ALL_TABLES)
async def test_a_read_only_role_cannot_update_any_table(
    role_sessions: Sessions, role: Role, table: str
) -> None:
    column = first_column(table)
    await refused(role_sessions(role), f"UPDATE {table} SET {column} = {column}")


async def test_the_write_probe_sees_a_seeded_gateway_insert_grant(
    role_sessions: Sessions,
) -> None:
    probe = "INSERT INTO session (session_id, learner_key) VALUES (gen_random_uuid(), 'x')"
    await refused(role_sessions(Role.GATEWAY), probe)
    with widened("GRANT INSERT ON session TO sidis_gateway") as conn:
        assert is_allowed_as(conn, Role.GATEWAY, probe)
    await refused(role_sessions(Role.GATEWAY), probe)


@pytest.mark.parametrize("table", APPEND_ONLY)
async def test_update_and_delete_through_the_commit_engine_raise_on_append_only_tables(
    role_sessions: Sessions, table: str
) -> None:
    commit = role_sessions(Role.COMMIT)
    column = first_column(table)
    await refused(commit, f"UPDATE {table} SET {column} = {column}")
    await refused(commit, f"DELETE FROM {table}")
    await refused(commit, f"TRUNCATE {table}")


ENROLMENT_INSERTS = {
    "learner": "INSERT INTO learner (learner_key) VALUES ('syn_probe')",
    "consent_record": "INSERT INTO consent_record DEFAULT VALUES",
    "identity.identity_map": (
        f"INSERT INTO identity.identity_map (telegram_user_id, learner_key) "
        f"VALUES ({SYNTHETIC_TELEGRAM_IDS.start + 2}, 'syn_enrolled')"
    ),
}


@pytest.fixture
async def enrolled(sessions: async_sessionmaker) -> None:
    """A learner for the identity insert's foreign key, so only a privilege can refuse it."""
    await enrol_synthetic(sessions, "syn_enrolled", SYNTHETIC_TELEGRAM_IDS.start + 1)


@pytest.mark.parametrize("table", ENROLMENT_INSERTS)
async def test_the_commit_role_cannot_write_the_enrolment_tables(
    role_sessions: Sessions, enrolled: None, table: str
) -> None:
    commit = role_sessions(Role.COMMIT)
    await refused(commit, ENROLMENT_INSERTS[table])
    await refused(commit, f"DELETE FROM {table}")


@pytest.mark.parametrize("table", ENROLMENT_INSERTS)
async def test_the_enrolment_insert_probe_sees_a_seeded_commit_grant(
    role_sessions: Sessions, enrolled: None, table: str
) -> None:
    schema = table.rpartition(".")[0] or "public"
    with widened(
        f"GRANT USAGE ON SCHEMA {schema} TO sidis_commit; GRANT INSERT ON {table} TO sidis_commit"
    ) as conn:
        assert is_allowed_as(conn, Role.COMMIT, ENROLMENT_INSERTS[table])
    await refused(role_sessions(Role.COMMIT), ENROLMENT_INSERTS[table])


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


RAW_TURN = "INSERT INTO raw.turn_text (turn_id, body) VALUES (gen_random_uuid(), 'x')"
ROLE_STRINGS = {"sidis_commit", "sidis_enrol", "sidis_raw", "sidis_admin"}
ALLOWED = {
    "commit_engine": {"graph/commit.py"},
    "enrol_engine": {"admin/enrol.py"},
    "admin_engine": {"admin/bot.py"},
    "make_engine": {"db/session.py", "cli.py"},
    "create_async_engine": {"db/engine.py"},
    ".database_url": {"config.py", "cli.py"},
    "RAW_ROLE": {"db/session.py", "graph/commit.py"},
    "Role.COMMIT": {"db/session.py", "graph/commit.py", "gateway/app.py"},
    "Role.ENROL": {"db/session.py", "admin/enrol.py", "cli.py"},
    "Role.ADMIN": {"db/session.py", "admin/bot.py"},
    "sidis_strings": {"db/session.py", "graph/checkpoint.py"},
}


def names_used(path: Path) -> set[str]:
    """Every identifier, attribute, `Role.X` pair and role-name string a file mentions."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.alias):
            found.add(node.name)
        elif isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
            found.add(f".{node.attr}")
            if isinstance(node.value, ast.Name) and node.value.id == "Role":
                found.add(f"Role.{node.attr}")
        elif isinstance(node, ast.Constant) and node.value in ROLE_STRINGS:
            found.add("sidis_strings")
    return found


def users_of(name: str, root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*.py") if name in names_used(path)}


@pytest.mark.parametrize("name", sorted(ALLOWED))
def test_only_the_allowed_files_name_a_privileged_engine_or_role(name: str) -> None:
    assert users_of(name, SRC) <= ALLOWED[name]


def test_the_commit_enrol_and_admin_engines_each_have_their_one_user() -> None:
    assert users_of("commit_engine", SRC) == {"graph/commit.py"}
    assert users_of("enrol_engine", SRC) == {"admin/enrol.py"}
    assert users_of("admin_engine", SRC) == {"admin/bot.py"}


SNEAKY = {
    "make_engine": "from sidis.db.engine import make_engine\nmake_engine('x')\n",
    "create_async_engine": (
        "from sqlalchemy.ext.asyncio import create_async_engine\ncreate_async_engine('x')\n"
    ),
    "commit_engine": "from sidis.db.session import commit_engine\n",
    "enrol_engine": "from sidis.db.session import enrol_engine\n",
    "admin_engine": "from sidis.db.session import admin_engine\n",
    ".database_url": "from sidis.config import DatabaseSettings\nDatabaseSettings().database_url\n",
    "Role.COMMIT": "from sidis.db.session import Role\nRole.COMMIT\n",
    "Role.ENROL": "from sidis.db.session import Role\nRole.ENROL\n",
    "Role.ADMIN": "from sidis.db.session import Role\nRole.ADMIN\n",
    "RAW_ROLE": "from sidis.db.session import RAW_ROLE\n",
    "sidis_strings": "ROLE = 'sidis_commit'\n",
}


def test_every_guarded_name_has_a_seeded_probe() -> None:
    assert set(SNEAKY) == set(ALLOWED)


@pytest.mark.parametrize("name", sorted(SNEAKY))
def test_the_scan_sees_a_seeded_teacher_module(tmp_path: Path, name: str) -> None:
    (tmp_path / "teacher").mkdir()
    (tmp_path / "teacher" / "sneaky.py").write_text(SNEAKY[name])
    assert "teacher/sneaky.py" in users_of(name, tmp_path)


OWNER_URL_FUNCTIONS = {"_seed_chunk", "_setup_checkpointer"}


def functions_naming_the_owner_url(source: str) -> set[str]:
    """Functions of a module that read `.database_url`, the owner connection."""
    return {
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(
            isinstance(child, ast.Attribute) and child.attr == "database_url"
            for child in ast.walk(node)
        )
    }


def test_only_seeding_and_checkpointer_setup_use_the_owner_url_in_the_cli() -> None:
    found = functions_naming_the_owner_url((SRC / "cli.py").read_text())
    assert found == OWNER_URL_FUNCTIONS


def test_the_cli_scan_sees_the_owner_engine_in_a_tester_enrolment() -> None:
    sneaky = "async def _enrol_testers():\n    engine = make_engine(get_settings().database_url)\n"
    assert functions_naming_the_owner_url(sneaky) == {"_enrol_testers"}


def offenders(root: Path) -> dict[str, set[str]]:
    return {name: bad for name in ALLOWED if (bad := users_of(name, root) - ALLOWED[name])}


def test_the_real_tree_has_no_module_outside_the_allowlist() -> None:
    assert offenders(SRC) == {}


def test_a_seeded_teacher_module_that_builds_a_commit_engine_fails_the_allowlist() -> None:
    sneaky = SRC / "teacher" / "sneaky.py"
    sneaky.write_text(
        "from sidis.config import DatabaseSettings\n"
        "from sidis.db.engine import make_engine\n"
        "from sidis.db.session import Role\n"
        "make_engine(DatabaseSettings().url_for(Role.COMMIT))\n"
    )
    try:
        found = offenders(SRC)
    finally:
        sneaky.unlink()
    assert {"make_engine", "Role.COMMIT"} <= set(found)
    assert offenders(SRC) == {}


async def test_commit_reaches_raw_text_only_by_switching_to_the_raw_role(
    role_sessions: Sessions,
) -> None:
    commit = role_sessions(Role.COMMIT)
    await refused(commit, RAW_TURN)
    await refused(commit, "SELECT * FROM raw.turn_text")
    with widened(
        "GRANT USAGE ON SCHEMA raw TO sidis_commit; GRANT INSERT ON raw.turn_text TO sidis_commit"
    ) as conn:
        assert is_allowed_as(conn, Role.COMMIT, RAW_TURN)
    await refused(commit, RAW_TURN)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM raw.turn_text",
        "UPDATE raw.turn_text SET body = body",
        "DELETE FROM raw.turn_text",
        "SELECT * FROM public.session",
        "INSERT INTO public.session DEFAULT VALUES",
        "INSERT INTO public.conversation_turn DEFAULT VALUES",
    ],
)
async def test_the_raw_role_can_only_insert_raw_text(
    role_sessions: Sessions, statement: str
) -> None:
    with pytest.raises(DBAPIError) as raised:
        async with role_sessions(Role.COMMIT).begin() as session:
            await session.execute(text("SET LOCAL ROLE sidis_raw"))
            await session.execute(text(statement))
    assert getattr(raised.value.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE


TUTOR_READS = ("learner_chunk_state", "learning_chunk")
NOT_TUTOR_READS = [t for t in ALL_TABLES if t not in TUTOR_READS]
COMMIT_NEVER_UPDATES = ("learner_chunk_state", "escalation_item")


@pytest.mark.parametrize("table", TUTOR_READS)
async def test_the_tutor_role_reads_the_tables_load_state_reads(
    role_sessions: Sessions, table: str
) -> None:
    async with role_sessions(Role.TUTOR).begin() as session:
        await session.execute(text(f"SELECT * FROM {table}"))


@pytest.mark.parametrize("table", NOT_TUTOR_READS)
async def test_the_tutor_role_cannot_read_any_other_table(
    role_sessions: Sessions, table: str
) -> None:
    await refused(role_sessions(Role.TUTOR), f"SELECT * FROM {table}")


async def test_the_tutor_read_probe_sees_a_seeded_grant(role_sessions: Sessions) -> None:
    probe = "SELECT * FROM conversation_turn"
    await refused(role_sessions(Role.TUTOR), probe)
    with widened("GRANT SELECT ON conversation_turn TO sidis_tutor") as conn:
        assert is_allowed_as(conn, Role.TUTOR, probe)
    await refused(role_sessions(Role.TUTOR), probe)


@pytest.mark.parametrize("table", COMMIT_NEVER_UPDATES)
async def test_the_commit_role_cannot_update_the_tables_no_call_site_updates(
    role_sessions: Sessions, table: str
) -> None:
    column = first_column(table)
    await refused(role_sessions(Role.COMMIT), f"UPDATE {table} SET {column} = {column}")
    await refused(role_sessions(Role.COMMIT), f"UPDATE {table} SET {column} = NULL")


@pytest.mark.parametrize("table", COMMIT_NEVER_UPDATES)
async def test_the_commit_update_probe_sees_a_seeded_grant(
    role_sessions: Sessions, table: str
) -> None:
    probe = f"UPDATE {table} SET {first_column(table)} = NULL"
    with widened(f"GRANT UPDATE ON {table} TO sidis_commit") as conn:
        assert is_allowed_as(conn, Role.COMMIT, probe)
    await refused(role_sessions(Role.COMMIT), probe)
