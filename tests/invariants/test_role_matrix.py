"""The whole grant matrix. A new table or a widened grant fails here until a human decides."""

from collections import defaultdict

import psycopg

from tests.conftest import TEST_DB

READ_ALL = (
    "affective_cue",
    "competence_evidence",
    "consent_record",
    "conversation_turn",
    "escalation_item",
    "learner",
    "learner_chunk_state",
    "learning_chunk",
    "sentinel_review",
    "session",
    "state_transition_audit",
)

EXPECTED: dict[str, dict[str, set[str]]] = {
    "sidis_tutor": {f"public.{t}": {"SELECT"} for t in READ_ALL},
    "sidis_commit": {
        "public.learning_chunk": {"SELECT"},
        "public.session": {"SELECT", "INSERT", "UPDATE"},
        "public.conversation_turn": {"SELECT", "INSERT", "UPDATE"},
        "public.sentinel_review": {"SELECT", "INSERT", "UPDATE"},
        "public.learner_chunk_state": {"SELECT", "INSERT", "UPDATE"},
        "public.escalation_item": {"SELECT", "INSERT", "UPDATE"},
        "raw.turn_text": {"SELECT", "INSERT", "UPDATE"},
        "public.competence_evidence": {"SELECT", "INSERT"},
        "public.affective_cue": {"SELECT", "INSERT"},
        "public.state_transition_audit": {"SELECT", "INSERT"},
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
    "sidis_checkpoint": {},
    "sidis_examiner": {},
}


def granted(conn: psycopg.Connection) -> dict[str, dict[str, set[str]]]:
    rows = conn.execute(
        "SELECT grantee, table_schema || '.' || table_name, privilege_type "
        "FROM information_schema.role_table_grants "
        "WHERE grantee LIKE 'sidis\\_%' AND table_schema <> 'langgraph'"
    ).fetchall()
    out: dict[str, dict[str, set[str]]] = {role: defaultdict(set) for role in EXPECTED}
    for role, table, privilege in rows:
        out[role][table].add(privilege)
    return {role: dict(tables) for role, tables in out.items()}


def test_every_role_holds_exactly_its_planned_privileges(database_url: str) -> None:
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        assert granted(conn) == EXPECTED


def test_every_role_is_a_plain_login_role(database_url: str) -> None:
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        rows = conn.execute(
            "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolcanlogin "
            "FROM pg_roles WHERE rolname LIKE 'sidis\\_%'"
        ).fetchall()
    assert {r[0] for r in rows} == set(EXPECTED)
    assert all(r[1:5] == (False,) * 4 and r[5] for r in rows)


def test_the_checkpoint_role_owns_nothing_outside_the_langgraph_schema(database_url: str) -> None:
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        rows = conn.execute(
            "SELECT has_schema_privilege('sidis_checkpoint', s, 'USAGE'), "
            "has_schema_privilege('sidis_checkpoint', s, 'CREATE') "
            "FROM unnest(ARRAY['public', 'identity', 'raw']) s"
        ).fetchall()
    assert rows[0] == (True, False)
    assert rows[1:] == [(False, False)] * 2
