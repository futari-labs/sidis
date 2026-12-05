"""The ACL guard fails a test that leaves a guarded role changed, whatever kind of change it is.

Each case runs a small suite with the guard on a scratch role, database and template, so no case
touches the real `sidis_*` roles or `template1` that other runs share. The cases cover every kind
of change the guard reads, the kinds only the full dump comparison sees, and the moments a change
can hide: before the first database test, in a module fixture's teardown, in a session fixture's
teardown, and behind a teardown that skips.

A scratch suite changes shared objects of the cluster (a role, a parameter, `postgres`). It holds
the guard lock exclusively for its whole run, so a concurrent suite's guard never reads it.
"""

from collections.abc import Iterator

import psycopg
import pytest
from tools.live import dbenv

from sidis.db.session import RAW_ROLE, Role
from tests.acl import TEMPLATE_LOCK, advisory_lock, exclusive_guard_lock
from tests.conftest import RUN_SCOPE

pytest_plugins = ["pytester"]

SUFFIX = dbenv.worktree_name()
ROLE = f"sidis_guard_{SUFFIX}"
OTHER = f"guardother_{SUFFIX}"
LOOKALIKE = f"{ROLE}_twin"
OWNER = f"guardowner_{SUFFIX}"
NEW = f"{ROLE}_new"
NEW_LOGIN = f"guardlogin_{SUFFIX}"
NEW_SUPER = f"guardsuper_{SUFFIX}"
DATABASE = f"sidis_guard_db_{SUFFIX}"
TEMPLATE = f"sidis_guard_tpl_{SUFFIX}"
SCRATCH_ROLES = (ROLE, OTHER, LOOKALIKE, OWNER, NEW, NEW_LOGIN, NEW_SUPER)

SETUP = """
CREATE SCHEMA app;
CREATE TABLE app.t (a int, b int);
CREATE VIEW app.v AS SELECT a FROM app.t;
CREATE MATERIALIZED VIEW app.mv AS SELECT a FROM app.t;
CREATE SEQUENCE app.sq;
CREATE FUNCTION app.f() RETURNS int LANGUAGE sql AS 'SELECT 1';
CREATE FUNCTION app.g() RETURNS int LANGUAGE sql AS 'SELECT 1';
CREATE PROCEDURE app.p() LANGUAGE sql AS 'SELECT 1';
CREATE TYPE app.ty AS ENUM ('a');
CREATE FOREIGN DATA WRAPPER fdw;
CREATE SERVER srv FOREIGN DATA WRAPPER fdw;
CREATE FOREIGN TABLE app.ft (a int) SERVER srv;
CREATE TABLE app.t2 (a int);
CREATE TABLE app.parent (a int PRIMARY KEY);
CREATE TABLE app.child (a int REFERENCES app.parent);
CREATE FUNCTION app.trg() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';
CREATE TRIGGER tg BEFORE INSERT ON app.t FOR EACH ROW EXECUTE FUNCTION app.trg();
CREATE FUNCTION app.dfn() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1';
GRANT USAGE ON SCHEMA app TO {R};
GRANT SELECT ON app.t TO {R};
GRANT SELECT ON app.t2 TO {R};
"""

# Every statement leaves one change behind, in the database named first.
LEAKS: dict[str, tuple[str, str]] = {
    "membership": ("{D}", "GRANT pg_monitor TO {R}"),
    "attribute": ("{D}", "ALTER ROLE {R} CONNECTION LIMIT 7"),
    "inherit": ("{D}", "ALTER ROLE {R} NOINHERIT"),
    "valid_until": ("{D}", "ALTER ROLE {R} VALID UNTIL '2099-01-01'"),
    "password": ("{D}", "ALTER ROLE {R} PASSWORD 'not-a-real-password'"),
    "setting": ("{D}", "ALTER ROLE {R} SET statement_timeout = '5s'"),
    "setting_in_test_database": (
        "{D}",
        "ALTER ROLE {R} IN DATABASE {D} SET statement_timeout = '5s'",
    ),
    "setting_in_postgres": (
        "{D}",
        "ALTER ROLE {R} IN DATABASE postgres SET statement_timeout = '5s'",
    ),
    "database_setting": ("{D}", "ALTER DATABASE {D} SET statement_timeout = '5s'"),
    "table_privilege": ("{D}", "GRANT INSERT ON app.t TO {R}"),
    "table_grant_option": ("{D}", "GRANT SELECT ON app.t TO {R} WITH GRANT OPTION"),
    "column": ("{D}", "GRANT UPDATE (a) ON app.t TO {R}"),
    "schema": ("{D}", "GRANT CREATE ON SCHEMA app TO {R}"),
    "schema_grant_option": ("{D}", "GRANT USAGE ON SCHEMA app TO {R} WITH GRANT OPTION"),
    "default_in_schema": (
        "{D}",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT ON TABLES TO {R}",
    ),
    "default_global": ("{D}", "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {R}"),
    "default_global_to_public": (
        "{D}",
        "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO PUBLIC",
    ),
    "database_privilege": ("{D}", "GRANT CREATE, TEMPORARY ON DATABASE {D} TO {R}"),
    "database_owner": ("{D}", "ALTER DATABASE {D} OWNER TO {R}"),
    "view": ("{D}", "GRANT SELECT ON app.v TO {R}"),
    "matview": ("{D}", "GRANT SELECT ON app.mv TO {R}"),
    "sequence": ("{D}", "GRANT USAGE ON SEQUENCE app.sq TO {R}"),
    "foreign_table": ("{D}", "GRANT SELECT ON app.ft TO {R}"),
    "function": ("{D}", "GRANT EXECUTE ON FUNCTION pg_catalog.pg_read_binary_file(text) TO {R}"),
    "procedure": ("{D}", "GRANT EXECUTE ON PROCEDURE app.p() TO {R}"),
    "type": ("{D}", "GRANT USAGE ON TYPE app.ty TO {R}"),
    "foreign_data_wrapper": ("{D}", "GRANT USAGE ON FOREIGN DATA WRAPPER fdw TO {R}"),
    "foreign_server": ("{D}", "GRANT USAGE ON FOREIGN SERVER srv TO {R}"),
    "language": ("{D}", "GRANT USAGE ON LANGUAGE sql TO {R}"),
    "large_object": ("{D}", "SELECT lo_create(990077); GRANT SELECT ON LARGE OBJECT 990077 TO {R}"),
    "parameter": ("{D}", "GRANT SET ON PARAMETER log_statement TO {R}"),
    "public_table": ("{D}", "GRANT SELECT ON app.t TO PUBLIC"),
    "public_view": ("{D}", "GRANT SELECT ON app.v TO PUBLIC"),
    "public_schema": ("{D}", "GRANT USAGE ON SCHEMA app TO PUBLIC"),
    "owner_of_a_function": ("{D}", "ALTER FUNCTION app.g() OWNER TO {R}"),
    "owner_of_a_type": ("{D}", "ALTER TYPE app.ty OWNER TO {R}"),
    "owner_of_a_view": ("{D}", "ALTER VIEW app.v OWNER TO {R}"),
    "owner_of_a_schema": ("{D}", "ALTER SCHEMA app OWNER TO {R}"),
    "security_definer": (
        "{D}",
        "CREATE FUNCTION app.d() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
    ),
    "disable_foreign_key_triggers": ("{D}", "ALTER TABLE app.child DISABLE TRIGGER ALL"),
    "second_run_role": ("{D}", "ALTER ROLE {O} CONNECTION LIMIT 7"),
    "grantor_only": ("{D}", "ALTER TABLE app.t2 OWNER TO {W}"),
    "template_database_privilege": ("{D}", "GRANT CREATE ON DATABASE {T} TO {R}"),
    "schema_in_postgres": ("postgres", "GRANT CREATE ON SCHEMA public TO {R}"),
    "default_in_postgres": (
        "postgres",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {R}",
    ),
}

# Changes the per-test rows do not read. Each runs in a module of its own, which is where the
# full comparison of every catalog blames it.
FULL_LEAKS: dict[str, tuple[str, str]] = {
    "rule": ("{D}", "CREATE RULE r AS ON INSERT TO app.t DO INSTEAD NOTHING"),
    "rls_enable": ("{D}", "ALTER TABLE app.t ENABLE ROW LEVEL SECURITY"),
    "rls_force": ("{D}", "ALTER TABLE app.t FORCE ROW LEVEL SECURITY"),
    "policy": ("{D}", "CREATE POLICY p ON app.t USING (true)"),
    "disable_trigger": ("{D}", "ALTER TABLE app.t DISABLE TRIGGER ALL"),
    "replica_identity": ("{D}", "ALTER TABLE app.t REPLICA IDENTITY FULL"),
    "event_trigger": (
        "{D}",
        "CREATE FUNCTION app.et() RETURNS event_trigger LANGUAGE plpgsql AS 'BEGIN END'; "
        "CREATE EVENT TRIGGER et ON ddl_command_start EXECUTE FUNCTION app.et()",
    ),
    "publication": ("{D}", "CREATE PUBLICATION pub FOR TABLE app.t"),
    "function_body": (
        "{D}",
        "CREATE OR REPLACE FUNCTION app.dfn() RETURNS int LANGUAGE sql SECURITY DEFINER "
        "AS 'SELECT 2'",
    ),
    "function_search_path": ("{D}", "ALTER FUNCTION app.dfn() SET search_path = pg_temp"),
    "new_role_named_like_a_run_role": ("postgres", "CREATE ROLE {N}"),
    "new_login_role": ("postgres", "CREATE ROLE {LOGIN} LOGIN"),
    "new_superuser": ("postgres", "CREATE ROLE {SUPER} SUPERUSER"),
    "template_security_definer": (
        "{T}",
        "CREATE FUNCTION public.d() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
    ),
    "template_schema_grant": ("{T}", "GRANT CREATE ON SCHEMA public TO {R}"),
    "template_public_grant": ("{T}", "GRANT CREATE ON SCHEMA public TO PUBLIC"),
    "template_rule": (
        "{T}",
        "CREATE TABLE public.x (a int); CREATE RULE r AS ON INSERT TO public.x DO INSTEAD NOTHING",
    ),
}

NAMES = {
    "{R}": ROLE,
    "{O}": OTHER,
    "{L}": LOOKALIKE,
    "{W}": OWNER,
    "{N}": NEW,
    "{LOGIN}": NEW_LOGIN,
    "{SUPER}": NEW_SUPER,
    "{D}": DATABASE,
    "{T}": TEMPLATE,
}

CONFTEST = f"""
import os

import pytest

from tests.acl import AclGuard, Scope


def pytest_configure(config):
    scope = Scope(({ROLE!r}, {OTHER!r}), {DATABASE!r}, {ROLE!r}, {TEMPLATE!r}, lock=False)
    config.pluginmanager.register(AclGuard(scope), "acl-guard")


@pytest.fixture(scope="session")
def database_url(request):
    with request.config.pluginmanager.get_plugin("acl-guard").watching_database(lambda: None):
        yield "unused"
"""

LEAK_FUNCTION = f"""
import psycopg

NAMES = {NAMES!r}


def fill(text):
    for placeholder, name in NAMES.items():
        text = text.replace(placeholder, name)
    return text


def leak(sql, database="{{D}}"):
    with psycopg.connect(f"dbname={{fill(database)}}", autocommit=True) as conn:
        conn.execute(fill(sql))
"""


def fill(text: str) -> str:
    for placeholder, name in NAMES.items():
        text = text.replace(placeholder, name)
    return text


def run_sql(database: str, sql: str) -> None:
    with psycopg.connect(f"dbname={fill(database)}", autocommit=True) as conn:
        conn.execute(fill(sql))  # type: ignore[arg-type]


def drop_scratch() -> None:
    dbenv.drop_database(DATABASE)
    dbenv.drop_database(TEMPLATE)
    with psycopg.connect("dbname=postgres", autocommit=True) as conn:
        found = conn.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (list(SCRATCH_ROLES),)
        ).fetchall()
        for (role,) in found:
            conn.execute(f'DROP OWNED BY "{role}"')  # type: ignore[arg-type]
            conn.execute(f'REVOKE SET ON PARAMETER log_statement FROM "{role}"')  # type: ignore[arg-type]
            conn.execute(f'DROP ROLE "{role}"')  # type: ignore[arg-type]


def copy_template() -> None:
    """A scratch template that is a copy of template1, then the scratch database copied from it."""
    dbenv.create_database(TEMPLATE)
    with advisory_lock(TEMPLATE_LOCK), psycopg.connect("dbname=postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{DATABASE}" TEMPLATE "{TEMPLATE}"')  # type: ignore[arg-type]


@pytest.fixture
def scratch() -> Iterator[None]:
    """Scratch roles, template and database, made and dropped under the exclusive guard lock."""
    with exclusive_guard_lock():
        try:
            drop_scratch()
            for role in (ROLE, OTHER, LOOKALIKE, OWNER):
                run_sql("postgres", f'CREATE ROLE "{role}"')
            copy_template()
            run_sql(DATABASE, SETUP)
            yield
        finally:
            drop_scratch()
            with psycopg.connect("dbname=postgres") as conn:
                left = conn.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname = ANY(%s)", (list(SCRATCH_ROLES),)
                ).fetchone()
                acl = conn.execute(
                    "SELECT 1 FROM pg_parameter_acl WHERE paracl::text LIKE %s", (f"%{ROLE}%",)
                )
                assert left is None
                assert acl.fetchone() is None


def errored(result: pytest.RunResult) -> set[str]:
    return {
        line.removeprefix("ERROR ").split(" - ")[0]
        for line in result.outlines
        if line.startswith("ERROR ")
    }


def run_suite(pytester: pytest.Pytester, conftest: str = "", **files: str) -> pytest.RunResult:
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function\n")
    pytester.makeconftest(CONFTEST + conftest)
    pytester.makepyfile(leaklib=LEAK_FUNCTION, **files)
    return pytester.runpytest("-rE", "-p", "no:cacheprovider")


def test_the_real_suite_registers_the_guard_for_every_role_it_must_watch(
    request: pytest.FixtureRequest,
) -> None:
    guard = request.config.pluginmanager.get_plugin("acl-guard")
    assert guard is not None
    assert guard.scope == RUN_SCOPE  # type: ignore[attr-defined]
    assert set(RUN_SCOPE.roles) == {*(role.value for role in Role), RAW_ROLE}


def test_a_test_that_leaves_any_kind_of_change_fails_and_clean_tests_pass(
    pytester: pytest.Pytester, scratch: None
) -> None:
    module = f"""
import pytest

from leaklib import leak

LEAKS = {LEAKS!r}


def test_clean_before(database_url):
    pass


@pytest.mark.parametrize("name", list(LEAKS))
def test_leak(database_url, name):
    database, sql = LEAKS[name]
    leak(sql, database)


def test_clean_after(database_url):
    pass
"""
    result = run_suite(pytester, test_leaks=module)
    assert errored(result) == {f"test_leaks.py::test_leak[{name}]" for name in LEAKS}
    result.assert_outcomes(passed=len(LEAKS) + 2, errors=len(LEAKS))
    assert result.ret != 0


def test_a_suite_that_changes_nothing_passes(pytester: pytest.Pytester, scratch: None) -> None:
    result = run_suite(
        pytester,
        test_clean="def test_a(database_url): pass\n\ndef test_b(): pass\n",
    )
    result.assert_outcomes(passed=2)
    assert result.ret == 0


def test_a_change_made_before_the_first_database_test_fails_that_test(
    pytester: pytest.Pytester, scratch: None
) -> None:
    result = run_suite(
        pytester,
        test_early="""
from leaklib import leak


def test_leaks_first():
    leak("ALTER ROLE {R} CONNECTION LIMIT 9")


def test_uses_the_database(database_url):
    pass
""",
    )
    assert errored(result) == {"test_early.py::test_leaks_first"}
    assert result.ret != 0


def test_a_change_made_while_setting_up_a_fixture_before_the_database_is_not_absorbed(
    pytester: pytest.Pytester, scratch: None
) -> None:
    result = run_suite(
        pytester,
        test_setup="""
import pytest

from leaklib import leak


@pytest.fixture(scope="session", autouse=True)
def leaky():
    leak("ALTER ROLE {R} CONNECTION LIMIT 9")


def test_a(database_url):
    pass
""",
    )
    assert errored(result) == {"test_setup.py::test_a"}
    result.stdout.fnmatch_lines(["*after every fixture tore down*"])
    assert result.ret != 0


def test_a_leak_whose_teardown_skips_or_xfails_still_fails_and_is_not_absorbed(
    pytester: pytest.Pytester, scratch: None
) -> None:
    result = run_suite(
        pytester,
        test_skips="""
import pytest

from leaklib import leak


@pytest.fixture
def skips():
    yield
    pytest.skip("teardown skips")


@pytest.fixture
def xfails():
    yield
    pytest.xfail("teardown xfails")


def test_skip_leak(skips):
    leak("ALTER ROLE {R} CONNECTION LIMIT 9")


def test_xfail_leak(xfails):
    leak("ALTER ROLE {R} VALID UNTIL '2099-01-01'")


def test_uses_the_database(database_url):
    pass
""",
    )
    assert errored(result) == {"test_skips.py::test_skip_leak", "test_skips.py::test_xfail_leak"}
    result.stdout.fnmatch_lines(["*after every fixture tore down*"])
    assert result.ret != 0


def test_a_leak_in_a_module_fixture_teardown_is_reported_with_its_likely_source(
    pytester: pytest.Pytester, scratch: None
) -> None:
    result = run_suite(
        pytester,
        test_one="""
import pytest

from leaklib import leak


@pytest.fixture(scope="module")
def leaky():
    yield
    leak("ALTER ROLE {R} CONNECTION LIMIT 9")


def test_a(database_url, leaky):
    pass


def test_b(database_url, leaky):
    pass
""",
        test_two="def test_c(database_url): pass\n",
    )
    assert errored(result) == {"test_one.py::test_b"}
    result.stdout.fnmatch_lines(["*last test of its module*"])


def test_a_leak_in_a_session_fixture_teardown_is_blamed_on_the_last_test(
    pytester: pytest.Pytester, scratch: None
) -> None:
    result = run_suite(
        pytester,
        test_late="""
import pytest

from leaklib import leak


@pytest.fixture(scope="session", autouse=True)
def leaky():
    yield
    leak("ALTER ROLE {R} CONNECTION LIMIT 9")


def test_a(database_url):
    pass
""",
    )
    assert errored(result) == {"test_late.py::test_a"}
    result.stdout.fnmatch_lines(["*last test of its module*"])
    assert result.ret != 0


def test_a_leak_after_the_last_test_fails_the_session(
    pytester: pytest.Pytester, scratch: None
) -> None:
    result = run_suite(
        pytester,
        conftest="""

def pytest_sessionfinish(session):
    from leaklib import leak

    leak("ALTER ROLE {R} CONNECTION LIMIT 9")
""",
        test_clean="def test_a(database_url): pass\n",
    )
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*after every fixture tore down*"])
    assert result.ret != 0


def test_a_change_only_the_full_comparison_reads_fails_the_module_that_left_it(
    pytester: pytest.Pytester, scratch: None
) -> None:
    modules = {
        f"test_full_{name}": f"""
from leaklib import leak


def test_leak(database_url):
    leak({sql!r}, {database!r})
"""
        for name, (database, sql) in FULL_LEAKS.items()
    }
    result = run_suite(pytester, **modules)
    assert errored(result) == {f"test_full_{name}.py::test_leak" for name in FULL_LEAKS}
    result.assert_outcomes(passed=len(FULL_LEAKS), errors=len(FULL_LEAKS))
    result.stdout.fnmatch_lines(["*last test of its module (test_full_*)*"])
    assert result.ret != 0


def test_a_change_to_a_role_that_only_looks_like_a_run_role_passes(
    pytester: pytest.Pytester, scratch: None
) -> None:
    result = run_suite(
        pytester,
        test_lookalike="""
from leaklib import leak


def test_a(database_url):
    leak("ALTER ROLE {L} CONNECTION LIMIT 3", "postgres")
    leak("ALTER ROLE {L} SET statement_timeout = '5s'", "postgres")
    leak("GRANT pg_monitor TO {L}", "postgres")
    leak("GRANT SELECT ON app.t TO {L}")


def test_b(database_url):
    pass
""",
    )
    result.assert_outcomes(passed=2)
    assert result.ret == 0


def test_a_template_that_already_holds_a_security_definer_function_stops_the_session(
    pytester: pytest.Pytester, scratch: None
) -> None:
    run_sql(
        "{T}", "CREATE FUNCTION public.d() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'"
    )
    result = run_suite(pytester, test_clean="def test_a(database_url): pass\n")
    result.stderr.fnmatch_lines(["*grants a role a right or defines a function*"])
    assert result.ret == pytest.ExitCode.USAGE_ERROR
