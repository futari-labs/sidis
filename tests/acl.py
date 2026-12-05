"""The suite fails when a test leaves a role's grants, memberships, attributes or settings changed.

`cluster_rows` and `database_rows` snapshot what decides what the guarded roles (`Scope.roles`) may
do, as comparable lists. `AclGuard` is the pytest plugin that compares them with the migrated state
after every test (module and session fixtures included) and once more when the session ends.

- cluster-wide: attributes, a hash of each password, memberships, role-wide settings, and the
  ACLs of parameters and tablespaces;
- per database, for `postgres` and the test database: the ACL of every object of every kind that
  names a role as grantee or grantor, that a role owns, or that is granted to PUBLIC, with grant
  options and grantor; the objects a role owns; default privileges with or without a schema; every
  SECURITY DEFINER function; and the database's own owner, ACL and role settings.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest

from sidis.db.session import RAW_ROLE, Role

Row = tuple[str, ...]
Snapshot = dict[str, list[Row]]

ROLES = (*(role.value for role in Role), RAW_ROLE)


@dataclass(frozen=True)
class Scope:
    """The roles a run guards and the one database it creates."""

    roles: tuple[str, ...]
    database: str


def who(oid_column: str) -> str:
    return f"CASE WHEN {oid_column} = 0 THEN 'PUBLIC' ELSE {oid_column}::regrole::text END"


# kind, FROM clause, object name, ACL column, owner column (None when the ACL has no owner).
LOCAL_ACLS: list[tuple[str, str, str, str, str | None]] = [
    (
        "CASE c.relkind WHEN 'v' THEN 'view' WHEN 'm' THEN 'matview' WHEN 'S' THEN 'sequence' "
        "WHEN 'f' THEN 'foreign table' ELSE 'table' END",
        "pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace",
        "n.nspname || '.' || c.relname",
        "c.relacl",
        "c.relowner",
    ),
    (
        "'column'",
        "pg_attribute t JOIN pg_class c ON c.oid = t.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace",
        "n.nspname || '.' || c.relname || '.' || t.attname",
        "t.attacl",
        "c.relowner",
    ),
    ("'schema'", "pg_namespace n", "n.nspname", "n.nspacl", "n.nspowner"),
    (
        "CASE p.prokind WHEN 'p' THEN 'procedure' ELSE 'function' END",
        "pg_proc p",
        "p.oid::regprocedure::text",
        "p.proacl",
        "p.proowner",
    ),
    ("'type'", "pg_type t", "t.oid::regtype::text", "t.typacl", "t.typowner"),
    (
        "'default'",
        "pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace",
        "d.defaclobjtype::text || ' of ' || d.defaclrole::regrole::text || ' in '"
        " || coalesce(n.nspname, 'every schema')",
        "d.defaclacl",
        "d.defaclrole",
    ),
    ("'foreign data wrapper'", "pg_foreign_data_wrapper f", "f.fdwname", "f.fdwacl", "f.fdwowner"),
    ("'foreign server'", "pg_foreign_server s", "s.srvname", "s.srvacl", "s.srvowner"),
    ("'language'", "pg_language l", "l.lanname", "l.lanacl", "l.lanowner"),
    ("'large object'", "pg_largeobject_metadata m", "m.oid::text", "m.lomacl", "m.lomowner"),
]
THIS_DATABASE = (
    "'database'",
    "pg_database db",
    "'this database'",
    "db.datacl",
    "db.datdba",
    "db.datname = current_database()",
)
SHARED_ACLS: list[tuple[str, str, str, str, str | None]] = [
    ("'tablespace'", "pg_tablespace t", "t.spcname", "t.spcacl", "t.spcowner"),
    ("'parameter'", "pg_parameter_acl p", "p.parname", "p.paracl", None),
]

ROLES_CTE = "WITH r AS (SELECT oid FROM pg_roles WHERE rolname = ANY(%(roles)s))"


def acl_block(
    kind: str, source: str, name: str, acl: str, owner: str | None, where: str = "true"
) -> str:
    """The ACL entries of one catalog that concern a role, or PUBLIC, or an object a role owns."""
    owned = f" OR {owner} IN (SELECT oid FROM r)" if owner else ""
    return f"""
SELECT {kind}, {name}, {who("a.grantee")}, a.privilege_type,
       'by ' || {who("a.grantor")} || CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END
FROM {source}, LATERAL aclexplode({acl}) a
WHERE ({where}) AND (a.grantee = 0 OR a.grantee IN (SELECT oid FROM r)
                     OR a.grantor IN (SELECT oid FROM r){owned})"""


def owner_block(shared: bool) -> str:
    dbid = "0" if shared else "(SELECT oid FROM pg_database WHERE datname = current_database())"
    return f"""
SELECT 'owns', pg_describe_object(d.classid, d.objid, d.objsubid), d.refobjid::regrole::text,
       '', ''
FROM pg_shdepend d
WHERE d.deptype = 'o' AND d.refobjid IN (SELECT oid FROM r) AND d.dbid = {dbid}"""


CLUSTER_SQL = (
    ROLES_CTE
    + """
SELECT 'attribute', au.rolname, a.name, a.value, ''
FROM pg_authid au, LATERAL (VALUES
    ('rolsuper', rolsuper::text), ('rolinherit', rolinherit::text),
    ('rolcreaterole', rolcreaterole::text), ('rolcreatedb', rolcreatedb::text),
    ('rolcanlogin', rolcanlogin::text), ('rolreplication', rolreplication::text),
    ('rolbypassrls', rolbypassrls::text), ('rolconnlimit', rolconnlimit::text),
    ('rolvaliduntil', coalesce(rolvaliduntil::text, '')),
    ('rolpassword', md5(coalesce(rolpassword, '<none>')))
) AS a(name, value)
WHERE rolname = ANY(%(roles)s)
UNION ALL
SELECT 'member', roleid::regrole::text, member::regrole::text,
       'inherit=' || inherit_option || ' set=' || set_option || ' admin=' || admin_option,
       'by ' || grantor::regrole::text
FROM pg_auth_members
WHERE roleid IN (SELECT oid FROM r) OR member IN (SELECT oid FROM r)
UNION ALL
SELECT 'setting', coalesce(ro.rolname, 'every role'), 'every database', c, ''
FROM pg_db_role_setting s LEFT JOIN pg_roles ro ON ro.oid = s.setrole, unnest(s.setconfig) AS c
WHERE s.setdatabase = 0 AND (s.setrole = 0 OR s.setrole IN (SELECT oid FROM r))"""
    + "".join("\nUNION ALL" + acl_block(*block) for block in SHARED_ACLS)
    + "\nUNION ALL"
    + owner_block(shared=True)
    + "\nORDER BY 1, 2, 3, 4, 5"
)

DATABASE_SQL = (
    ROLES_CTE
    + acl_block(*LOCAL_ACLS[0])
    + "".join("\nUNION ALL" + acl_block(*block) for block in LOCAL_ACLS[1:])
    + "\nUNION ALL"
    + acl_block(*THIS_DATABASE)
    + "\nUNION ALL"
    + owner_block(shared=False)
    + """
UNION ALL
SELECT 'database owner', 'this database', datdba::regrole::text, '', ''
FROM pg_database WHERE datname = current_database()
UNION ALL
SELECT 'setting', coalesce(ro.rolname, 'every role'), 'this database', c, ''
FROM pg_db_role_setting s JOIN pg_database db ON db.oid = s.setdatabase
     LEFT JOIN pg_roles ro ON ro.oid = s.setrole, unnest(s.setconfig) AS c
WHERE db.datname = current_database()
  AND (s.setrole = 0 OR s.setrole IN (SELECT oid FROM r))
UNION ALL
SELECT 'security definer', p.oid::regprocedure::text, p.proowner::regrole::text, '', ''
FROM pg_proc p WHERE p.prosecdef
ORDER BY 1, 2, 3, 4, 5"""
)


def cluster_rows(conn: psycopg.Connection, scope: Scope) -> list[Row]:
    return conn.execute(CLUSTER_SQL, {"roles": list(scope.roles)}).fetchall()  # type: ignore[arg-type]


def database_rows(conn: psycopg.Connection, scope: Scope) -> list[Row]:
    return conn.execute(DATABASE_SQL, {"roles": list(scope.roles)}).fetchall()  # type: ignore[arg-type]


def acl_rows(conn: psycopg.Connection, scope: Scope) -> list[Row]:
    return cluster_rows(conn, scope) + database_rows(conn, scope)


def acls(name: str) -> list[Row]:
    """One database's ACLs for the default roles. The same migrations give equal lists."""
    with psycopg.connect(f"dbname={name}") as conn:
        return database_rows(conn, Scope(ROLES, name))


def has_grant(rows: list[Row], kind: str, name: str, grantee: str, privilege: str) -> bool:
    return any(row[:4] == (kind, name, grantee, privilege) for row in rows)


def acl_changes(before: dict[str, list[Row]], after: dict[str, list[Row]], shown: int = 8) -> str:
    """The rows each snapshot part lost and gained, cut to `shown` rows each way."""
    parts = []
    for name in sorted(before.keys() | after.keys()):
        old, new = set(before.get(name, [])), set(after.get(name, []))
        for verb, rows in (("removed", old - new), ("added", new - old)):
            if rows:
                cut = sorted(rows)[:shown]
                more = f" (and {len(rows) - shown} more)" if len(rows) > shown else ""
                parts.append(f"{verb} in {name}: {cut}{more}")
    return "; ".join(parts)


class AclGuard:
    """Fails the test that changes a guarded role, and the session if anything is left changed."""

    def __init__(self, scope: Scope) -> None:
        self.scope = scope
        self.connections: dict[str, psycopg.Connection] = {}
        self.expected: Snapshot | None = None
        self.reported: Snapshot = {}

    def connection(self, database: str) -> psycopg.Connection:
        conn = self.connections.get(database)
        if conn is None or conn.closed:
            conn = psycopg.connect(f"dbname={database}", autocommit=True)
            self.connections[database] = conn
        return conn

    def snapshot(self) -> Snapshot:
        rows = {"cluster": cluster_rows(self.connection("postgres"), self.scope)}
        for database in list(self.connections):
            rows[database] = database_rows(self.connection(database), self.scope)
        return rows

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        if session.config.option.collectonly:
            return
        self.connection("postgres")
        self.expected = self.reported = self.snapshot()

    @contextmanager
    def watching_database(self, migrate: Callable[[], None]) -> Iterator[None]:
        """Guard the test database from the moment `migrate` has made it.

        A fixture that ran before this one has not changed the roles yet, so `migrate` starts
        from the state of the last check. Afterwards the roles and ACLs are the expected state.
        """
        before = self.snapshot()
        assert before == self.reported, (
            f"a fixture changed the ACLs before the database was migrated: "
            f"{self.changes(before, self.reported)}"
        )
        migrate()
        self.connection(self.scope.database)
        self.expected = self.reported = self.snapshot()
        try:
            yield
            now = self.snapshot()
            assert now == self.reported, (
                f"a fixture changed the ACLs: {self.changes(now, self.reported)}"
            )
        finally:
            self.connections.pop(self.scope.database).close()
            if self.expected:
                self.expected.pop(self.scope.database, None)
            self.reported.pop(self.scope.database, None)

    def changes(self, now: Snapshot, before: Snapshot | None) -> str:
        return acl_changes(before or {}, now)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_teardown(self, item: pytest.Item, nextitem: pytest.Item | None) -> Any:
        """Runs after the fixtures this teardown finished, so a leak in one is blamed here."""
        failed = False
        try:
            return (yield)
        except BaseException:
            failed = True
            raise
        finally:
            problem = self.problem(item, nextitem)
            if problem and not failed:
                pytest.fail(problem, pytrace=False)

    def problem(self, item: pytest.Item, nextitem: pytest.Item | None) -> str | None:
        if self.expected is None:
            return None
        now = self.snapshot()
        if now == self.reported:
            return None
        delta = self.changes(now, self.reported)
        self.reported = now
        if now == self.expected:
            return None
        message = f"this test left the guarded ACLs different from the migrations: {delta}"
        if nextitem is None or getattr(nextitem, "module", None) is not getattr(item, "module", 0):
            message += (
                ". It is the last test of its module, so the change may come from the teardown of "
                "a module or session fixture it finished"
            )
        return message

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        """Runs after every fixture has torn down, so a session fixture's teardown is seen."""
        if self.expected is None:
            return
        now = self.snapshot()
        for conn in self.connections.values():
            conn.close()
        self.connections.clear()
        if now != self.expected:
            reporter = session.config.pluginmanager.get_plugin("terminalreporter")
            changes = self.changes(now, self.expected)
            line = f"ACL guard: after every fixture tore down, the ACLs differ: {changes}"
            if reporter:
                reporter.write_line(line, red=True)
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
