"""The ACL guard fails a test that leaves a guarded role changed, whatever kind of change it is.

Each case runs a small suite with the guard on a scratch role and database, so no case touches
the real `sidis_*` roles that other runs share. The cases cover every kind of change the guard
reads, and the moments a change can hide: before the first database test, in a module fixture's
teardown, and in a session fixture's teardown.
"""

from collections.abc import Iterator

import psycopg
import pytest
from tools.live import dbenv

from sidis.db.session import RAW_ROLE, Role
from tests.conftest import RUN_SCOPE

pytest_plugins = ["pytester"]

SUFFIX = dbenv.worktree_name()
ROLE = f"sidis_guard_{SUFFIX}"
DATABASE = f"sidis_guard_{SUFFIX}"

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
GRANT USAGE ON SCHEMA app TO {R};
GRANT SELECT ON app.t TO {R};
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
    "schema_in_postgres": ("postgres", "GRANT CREATE ON SCHEMA public TO {R}"),
    "default_in_postgres": (
        "postgres",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {R}",
    ),
}

CONFTEST = f"""
import os

import pytest

from tests.acl import AclGuard, Scope


def pytest_configure(config):
    scope = Scope(({ROLE!r},), {DATABASE!r})
    config.pluginmanager.register(AclGuard(scope), "acl-guard")


@pytest.fixture(scope="session")
def database_url(request):
    with request.config.pluginmanager.get_plugin("acl-guard").watching_database(lambda: None):
        yield "unused"
"""

LEAK_FUNCTION = f"""
import psycopg


def leak(sql, database="{{D}}"):
    def fill(text):
        return text.replace("{{R}}", {ROLE!r}).replace("{{D}}", {DATABASE!r})

    with psycopg.connect(f"dbname={{fill(database)}}", autocommit=True) as conn:
        conn.execute(fill(sql))
"""


def run_sql(database: str, sql: str) -> None:
    with psycopg.connect(f"dbname={database.replace('{D}', DATABASE)}", autocommit=True) as conn:
        conn.execute(sql.replace("{R}", ROLE).replace("{D}", DATABASE))  # type: ignore[arg-type]


def drop_scratch() -> None:
    dbenv.drop_database(DATABASE)
    with psycopg.connect("dbname=postgres", autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
    if exists:
        run_sql("postgres", "DROP OWNED BY {R}")
        run_sql("postgres", "REVOKE SET ON PARAMETER log_statement FROM {R}")
        run_sql("postgres", "DROP ROLE {R}")


@pytest.fixture
def scratch() -> Iterator[None]:
    drop_scratch()
    run_sql("postgres", "CREATE ROLE {R}")
    dbenv.create_database(DATABASE)
    run_sql(DATABASE, SETUP)
    try:
        yield
    finally:
        drop_scratch()
        with psycopg.connect("dbname=postgres") as conn:
            role = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
            acl = conn.execute(
                "SELECT 1 FROM pg_parameter_acl WHERE paracl::text LIKE %s", (f"%{ROLE}%",)
            )
            assert role is None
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


def test_a_change_made_while_setting_up_a_fixture_before_the_database_fails_the_session(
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
    result.stdout.fnmatch_lines(["*before the database was migrated*"])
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
