"""The parts of the full comparison that read text, tested on text.

`ALTER SYSTEM` is never run for real here: it writes `postgresql.auto.conf` for the whole shared
cluster. The comparison reads `pg_file_settings`, so its parsing is tested on rows of that view.
"""

from tests.acl import Scope
from tests.fingerprint import auto_conf_rows, hide_passwords, role_rows, schema_rows

SCOPE = Scope(("run_tutor", "run_commit"), "run_test_db", prefix="run_")

GLOBALS = """
--
-- PostgreSQL database cluster dump
--
\\restrict abc
CREATE ROLE run_tutor;
ALTER ROLE run_tutor WITH NOSUPERUSER INHERIT LOGIN PASSWORD 'SCRAM-SHA-256$4096:s$k:v';
CREATE ROLE run_commit;
ALTER ROLE run_commit WITH NOSUPERUSER INHERIT LOGIN;
CREATE ROLE run_new;
ALTER ROLE run_new WITH NOSUPERUSER NOLOGIN;
CREATE ROLE somebody;
ALTER ROLE somebody WITH NOSUPERUSER INHERIT NOLOGIN;
CREATE ROLE newcomer;
ALTER ROLE newcomer WITH NOSUPERUSER INHERIT LOGIN;
CREATE ROLE shared_reader;
ALTER ROLE shared_reader WITH NOSUPERUSER NOLOGIN;
GRANT shared_reader TO run_tutor GRANTED BY admin;
GRANT pg_monitor TO somebody GRANTED BY admin;
ALTER ROLE run_tutor IN DATABASE run_test_db SET statement_timeout TO '5s';
ALTER ROLE ALL SET search_path TO 'public';
"""


def test_the_cluster_dump_is_cut_to_the_guarded_roles_and_the_roles_that_look_like_them() -> None:
    rows, watched = role_rows(GLOBALS, SCOPE, known={"run_tutor", "run_commit", "somebody"})
    text = "\n".join(row[0] for row in rows)
    assert "ALTER ROLE run_tutor WITH" in text
    assert "run_new" in text
    assert "newcomer" in text
    assert "GRANT shared_reader TO run_tutor" in text
    assert "ALTER ROLE shared_reader" in text
    assert "ALTER ROLE ALL SET" in text
    assert "<test database>" in text
    assert "somebody" not in text
    assert "pg_monitor" not in text
    assert watched == {"run_tutor", "run_commit", "run_new", "newcomer", "shared_reader"}


def test_a_role_that_existed_before_the_run_is_not_guarded_because_of_its_name() -> None:
    known = {"run_tutor", "run_commit", "run_new", "newcomer"}
    rows, watched = role_rows(GLOBALS, SCOPE, known)
    assert not any("run_new" in row[0] or "newcomer" in row[0] for row in rows)
    assert watched == {"run_tutor", "run_commit", "shared_reader"}


def test_a_password_hash_is_replaced_by_a_digest_and_a_change_of_it_changes_the_digest() -> None:
    first = hide_passwords("ALTER ROLE r WITH PASSWORD 'SCRAM-SHA-256$one';")
    second = hide_passwords("ALTER ROLE r WITH PASSWORD 'SCRAM-SHA-256$two';")
    assert "SCRAM" not in first
    assert first != second
    assert first == hide_passwords("ALTER ROLE r WITH PASSWORD 'SCRAM-SHA-256$one';")


SCHEMA = """
--
-- PostgreSQL database dump
--
\\restrict token-1
CREATE DATABASE run_test_db WITH TEMPLATE = template0;
\\connect run_test_db
--
-- Name: TABLE t; Type: ACL; Schema: public; Owner: admin
--
GRANT SELECT ON TABLE public.t TO run_tutor;
GRANT SELECT ON TABLE public.t TO somebody;
GRANT SELECT ON TABLE public.t TO PUBLIC;
--
-- Name: f(); Type: FUNCTION; Schema: public; Owner: admin
--
CREATE FUNCTION public.f() RETURNS integer
    LANGUAGE sql SECURITY DEFINER
    AS $$SELECT 1$$;
\\unrestrict token-1
"""


def test_a_schema_dump_has_one_row_per_object_without_tokens_or_the_database_name() -> None:
    rows = schema_rows(SCHEMA, "run_test_db", {"run_tutor"})
    text = "\n".join(row[0] for row in rows)
    assert len(rows) == 3
    assert "restrict" not in text
    assert "run_test_db" not in text
    assert "<test database>" in text
    assert "SECURITY DEFINER" in text


def test_a_schema_dump_keeps_a_grant_to_a_guarded_role_or_to_public_and_drops_other_grants() -> (
    None
):
    text = "\n".join(row[0] for row in schema_rows(SCHEMA, "run_test_db", {"run_tutor"}))
    assert "TO run_tutor" in text
    assert "TO PUBLIC" in text
    assert "somebody" not in text


def test_the_entries_alter_system_wrote_are_the_only_file_settings_compared() -> None:
    rows = [
        ("max_connections", "100", "/data/postgresql.conf"),
        ("log_statement", "all", "/data/postgresql.auto.conf"),
        ("shared_buffers", "128MB", "/data/postgresql.conf"),
        ("work_mem", "64MB", "/var/lib/postgresql/17/main/postgresql.auto.conf"),
    ]
    assert auto_conf_rows(rows) == [("log_statement", "all"), ("work_mem", "64MB")]
    assert auto_conf_rows(rows[:1] + rows[2:3]) == []
