"""The whole grant matrix. A new table or a widened grant fails here until a human decides.

The matrix is what Postgres reports for each role through `has_table_privilege` and
`has_any_column_privilege`, so a column-level grant, an inherited privilege and a table-level grant
all show up the same way. Each seeded control widens one grant inside a transaction that it rolls
back, and the check must report it.
"""

from collections import defaultdict

import psycopg
import pytest

from tests.conftest import TEST_DB

SCHEMAS = ("public", "identity", "raw", "langgraph")
ROLES = (
    "sidis_tutor",
    "sidis_commit",
    "sidis_enrol",
    "sidis_gateway",
    "sidis_checkpoint",
    "sidis_examiner",
    "sidis_raw",
    "sidis_admin",
)
COLUMN_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "REFERENCES")
TABLE_PRIVILEGES = ("DELETE", "TRUNCATE", "TRIGGER", "MAINTAIN")

Matrix = dict[str, dict[str, set[str]]]

EXPECTED: Matrix = {
    "sidis_tutor": {f"public.{t}": {"SELECT"} for t in ("learning_chunk", "learner_chunk_state")},
    "sidis_commit": {
        "public.session": {"SELECT", "INSERT", "UPDATE"},
        "public.conversation_turn": {"INSERT"},
        "public.sentinel_review": {"INSERT"},
        "public.learner_chunk_state": {"INSERT"},
        "public.escalation_item": {"INSERT"},
        "public.competence_evidence": {"INSERT"},
        "public.affective_cue": {"INSERT"},
        "public.state_transition_audit": {"INSERT"},
    },
    "sidis_enrol": {
        "public.learner": {"SELECT", "INSERT", "UPDATE"},
        "public.consent_record": {"SELECT", "INSERT", "UPDATE"},
        "identity.identity_map": {"SELECT", "INSERT", "UPDATE"},
    },
    "sidis_gateway": {
        "identity.identity_map": {"SELECT"},
        "public.consent_record": {"SELECT"},
    },
    "sidis_checkpoint": {
        "langgraph.checkpoint_migrations": {"SELECT"},
        "langgraph.checkpoints": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "langgraph.checkpoint_writes": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "langgraph.checkpoint_blobs": {"SELECT", "INSERT", "DELETE"},
    },
    "sidis_examiner": {},
    "sidis_raw": {"raw.turn_text": {"INSERT"}},
    "sidis_admin": {"public.escalation_item": {"SELECT"}, "public.conversation_turn": {"SELECT"}},
}
EXPECTED_COLUMN_ONLY = {
    ("sidis_admin", "public.escalation_item", "SELECT", column)
    for column in ("learner_key", "severity", "status", "created_at")
} | {("sidis_admin", "public.conversation_turn", "SELECT", "created_at")}

EXPECTED_SCHEMA_USAGE = {
    "public": set(ROLES),
    "identity": {"sidis_enrol", "sidis_gateway"},
    "raw": {"sidis_raw"},
    "langgraph": {"sidis_checkpoint"},
}
EXPECTED_MEMBERSHIPS = {("sidis_raw", "sidis_commit", False, True)}
LOGIN_ROLES = set(ROLES) - {"sidis_raw"}

COLUMN_ONLY_SQL = (
    "SELECT r.rolname, n.nspname || '.' || c.relname, p.priv, a.attname "
    "FROM pg_roles r, pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace, "
    "pg_attribute a, unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) AS p(priv) "
    "WHERE r.rolname = ANY(%s) AND c.relkind IN ('r', 'p') AND n.nspname = ANY(%s) "
    "AND c.relname NOT IN ('alembic_version') AND a.attrelid = c.oid AND a.attnum > 0 "
    "AND NOT a.attisdropped AND has_column_privilege(r.rolname, c.oid, a.attnum, p.priv) "
    "AND NOT has_table_privilege(r.rolname, c.oid, p.priv)"
)
ROLE_SETTINGS = {"sidis_admin": ["default_transaction_read_only=on"]}

TABLES_SQL = (
    "SELECT c.oid, n.nspname || '.' || c.relname FROM pg_class c "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE c.relkind IN ('r', 'p') AND n.nspname = ANY(%s) "
    "AND c.relname NOT IN ('alembic_version')"
)


def measured(conn: psycopg.Connection) -> Matrix:
    tables = conn.execute(TABLES_SQL, (list(SCHEMAS),)).fetchall()  # type: ignore[arg-type]
    out: Matrix = {role: defaultdict(set) for role in ROLES}  # type: ignore[misc]
    for role in ROLES:
        for oid, name in tables:
            for privilege in COLUMN_PRIVILEGES:
                row = conn.execute(
                    "SELECT has_any_column_privilege(%s, %s, %s)",  # type: ignore[arg-type]
                    (role, oid, privilege),
                ).fetchone()
                if row and row[0]:
                    out[role][name].add(privilege)
            for privilege in TABLE_PRIVILEGES:
                row = conn.execute(
                    "SELECT has_table_privilege(%s, %s, %s)",  # type: ignore[arg-type]
                    (role, oid, privilege),
                ).fetchone()
                if row and row[0]:
                    out[role][name].add(privilege)
    return {role: dict(found) for role, found in out.items()}


def column_only_grants(conn: psycopg.Connection) -> set[tuple[str, str, str, str]]:
    """Column grants that no table-level grant covers, so a column list cannot widen unseen."""
    rows = conn.execute(COLUMN_ONLY_SQL, (list(ROLES), list(SCHEMAS))).fetchall()  # type: ignore[arg-type]
    return {(role, table, priv, column) for role, table, priv, column in rows}


def schema_usage(conn: psycopg.Connection) -> dict[str, set[str]]:
    return {
        schema: {
            role
            for role in ROLES
            if conn.execute(
                "SELECT has_schema_privilege(%s, %s, 'USAGE')",  # type: ignore[arg-type]
                (role, schema),
            ).fetchone()[0]  # type: ignore[index]
        }
        for schema in SCHEMAS
    } | {
        f"create:{schema}": {
            role
            for role in ROLES
            if conn.execute(
                "SELECT has_schema_privilege(%s, %s, 'CREATE')",  # type: ignore[arg-type]
                (role, schema),
            ).fetchone()[0]  # type: ignore[index]
        }
        for schema in SCHEMAS
    }


def memberships(conn: psycopg.Connection) -> set[tuple[str, str, bool, bool]]:
    rows = conn.execute(
        "SELECT roleid::regrole::text, member::regrole::text, inherit_option, set_option "
        "FROM pg_auth_members WHERE roleid::regrole::text LIKE 'sidis\\_%' "
        "OR member::regrole::text LIKE 'sidis\\_%'"
    ).fetchall()
    return set(rows)


def violations(conn: psycopg.Connection) -> list[str]:
    found: list[str] = []
    actual = measured(conn)
    for role in ROLES:
        expected = EXPECTED[role]
        for table in sorted(set(actual[role]) | set(expected)):
            have, want = actual[role].get(table, set()), expected.get(table, set())
            if have != want:
                found.append(f"{role} on {table}: has {sorted(have)}, plan says {sorted(want)}")
    usage = schema_usage(conn)
    for schema in SCHEMAS:
        if usage[schema] != EXPECTED_SCHEMA_USAGE[schema]:
            found.append(f"USAGE on schema {schema}: {sorted(usage[schema])}")
        if usage[f"create:{schema}"]:
            found.append(f"CREATE on schema {schema}: {sorted(usage[f'create:{schema}'])}")
    column_only = column_only_grants(conn)
    if column_only != EXPECTED_COLUMN_ONLY:
        found.append(
            f"column grants: extra {sorted(column_only - EXPECTED_COLUMN_ONLY)}, "
            f"missing {sorted(EXPECTED_COLUMN_ONLY - column_only)}"
        )
    if memberships(conn) != EXPECTED_MEMBERSHIPS:
        found.append(f"role memberships: {sorted(memberships(conn))}")
    return found


@pytest.fixture
def conn(database_url: str):
    with psycopg.connect(f"dbname={TEST_DB}") as connection:
        yield connection
        connection.rollback()


def test_every_role_holds_exactly_its_planned_privileges(conn: psycopg.Connection) -> None:
    assert violations(conn) == []


def test_every_role_is_a_plain_role_and_only_sidis_raw_cannot_log_in(
    conn: psycopg.Connection,
) -> None:
    rows = conn.execute(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolreplication, "
        "rolcanlogin FROM pg_roles WHERE rolname LIKE 'sidis\\_%'"
    ).fetchall()
    assert {r[0] for r in rows} == set(ROLES)
    assert all(r[1:6] == (False,) * 5 for r in rows)
    assert {r[0] for r in rows if r[6]} == LOGIN_ROLES


def test_the_admin_role_defaults_every_transaction_to_read_only(conn: psycopg.Connection) -> None:
    rows = conn.execute(
        "SELECT rolname, rolconfig FROM pg_roles WHERE rolname LIKE 'sidis\\_%' "
        "AND rolconfig IS NOT NULL"
    ).fetchall()
    assert {name: config for name, config in rows} == ROLE_SETTINGS


def test_no_runtime_role_owns_a_table_a_schema_or_the_database(conn: psycopg.Connection) -> None:
    owned = conn.execute(
        "SELECT 'relation', relname FROM pg_class WHERE relowner::regrole::text LIKE 'sidis\\_%' "
        "UNION ALL SELECT 'schema', nspname FROM pg_namespace "
        "WHERE nspowner::regrole::text LIKE 'sidis\\_%' "
        "UNION ALL SELECT 'database', datname FROM pg_database "
        "WHERE datdba::regrole::text LIKE 'sidis\\_%'"
    ).fetchall()
    assert owned == []


@pytest.mark.parametrize(
    "widen",
    [
        pytest.param(
            "GRANT UPDATE (competence_level) ON competence_evidence TO sidis_commit",
            id="column-update-on-an-append-only-table",
        ),
        pytest.param("GRANT sidis_commit TO sidis_gateway", id="commit-membership"),
        pytest.param("GRANT sidis_raw TO sidis_commit WITH INHERIT TRUE", id="raw-inherit"),
        pytest.param("GRANT pg_write_all_data TO sidis_tutor", id="builtin-write-role"),
        pytest.param("GRANT SELECT ON session TO sidis_tutor", id="tutor-reads-session"),
        pytest.param("GRANT SELECT ON learner TO sidis_tutor", id="tutor-reads-learner"),
        pytest.param(
            "GRANT UPDATE ON learner_chunk_state TO sidis_commit", id="commit-updates-chunk-state"
        ),
        pytest.param(
            "GRANT UPDATE ON escalation_item TO sidis_commit", id="commit-updates-escalation"
        ),
        pytest.param("GRANT TRUNCATE ON langgraph.checkpoints TO sidis_checkpoint", id="truncate"),
        pytest.param("GRANT TRIGGER ON langgraph.checkpoints TO sidis_checkpoint", id="trigger"),
        pytest.param("GRANT CREATE ON SCHEMA langgraph TO sidis_checkpoint", id="schema-create"),
        pytest.param("GRANT SELECT ON raw.turn_text TO sidis_commit", id="raw-select"),
        pytest.param("GRANT SELECT ON identity.identity_map TO sidis_tutor", id="identity-read"),
        pytest.param("GRANT UPDATE ON conversation_turn TO sidis_commit", id="verdict-rewrite"),
        pytest.param("GRANT USAGE ON SCHEMA identity TO sidis_admin", id="admin-identity-usage"),
        pytest.param(
            "GRANT USAGE ON SCHEMA identity TO sidis_admin; "
            "GRANT SELECT ON identity.identity_map TO sidis_admin",
            id="admin-identity-read",
        ),
        pytest.param("GRANT UPDATE ON escalation_item TO sidis_admin", id="admin-update"),
        pytest.param(
            "GRANT UPDATE (status) ON escalation_item TO sidis_admin", id="admin-column-update"
        ),
        pytest.param("GRANT SELECT (body) ON raw.turn_text TO sidis_admin", id="admin-raw-column"),
        pytest.param("GRANT SELECT ON escalation_item TO sidis_admin", id="admin-table-select"),
        pytest.param(
            "GRANT SELECT (session_id) ON conversation_turn TO sidis_admin",
            id="admin-extra-turn-column",
        ),
        pytest.param("GRANT SELECT ON langgraph.checkpoints TO sidis_admin", id="admin-langgraph"),
        pytest.param("GRANT sidis_commit TO sidis_admin", id="admin-commit-membership"),
    ],
)
def test_the_matrix_check_reports_a_seeded_widening(conn: psycopg.Connection, widen: str) -> None:
    assert violations(conn) == []
    conn.execute(widen)  # type: ignore[arg-type]
    assert violations(conn) != []
    conn.rollback()
    assert violations(conn) == []
