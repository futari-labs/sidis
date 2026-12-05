"""The suite fails when a test leaves a role's grants, memberships, attributes or settings changed.

`cluster_rows` and `database_rows` snapshot what decides what the guarded roles (`Scope.roles`) may
do, as comparable lists. `AclGuard` is the pytest plugin that compares them with the reference
state after every test (module and session fixtures included). It also compares a full dump of
every role-relevant catalog (`tests/fingerprint.py`) at each module boundary and once more when
the session ends, so a kind of change these rows do not name still fails the suite.

- cluster-wide: attributes, a hash of each password, memberships, role-wide settings, the ACLs of
  parameters and tablespaces, and for every watched database its owner, ACL and role settings;
- per watched database (`postgres`, the test database, every other database a role may connect
  to): the ACL of every object of every kind that names a role as grantee or grantor, that a role
  owns, or that is granted to PUBLIC, with grant options and grantor; the objects a role owns;
  default privileges with or without a schema; every SECURITY DEFINER function; and how many
  triggers of each table are enabled, which a dump does not print for foreign-key triggers.

The template (`template1`) is read only at module boundaries and at the end, for a few
milliseconds under `TEMPLATE_LOCK`, because a connection to it blocks `CREATE DATABASE`. It must
hold no grant to a role and no SECURITY DEFINER function, since every database starts as a copy.

Snapshots take `GUARD_LOCK` shared. A test that must perturb the cluster on purpose takes it
exclusively (`exclusive_guard_lock`), so a concurrent suite never reads its transient state.
"""

import functools
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from _pytest.outcomes import Skipped, XFailed
from alembic import command
from tools.live import dbenv

from sidis.db.session import RAW_ROLE, Role
from tests import fingerprint

Row = tuple[str, ...]
Snapshot = dict[str, list[Row]]

ROLES = (*(role.value for role in Role), RAW_ROLE)

GUARD_LOCK = 270527
TEMPLATE_LOCK = 270528
ROLE_LOCK = 270529
SCRATCH_DATABASES = ("sidis_test_", "sidis_live_", "sidis_guard_")


@dataclass(frozen=True)
class Scope:
    """The roles a run guards, the one database it creates and the database it copies it from.

    A role created during the run fails the suite when its name starts with `prefix`, or when it
    can log in or is a superuser. `lock` is False for a scratch suite that runs inside a test that
    already holds the guard lock.
    """

    roles: tuple[str, ...]
    database: str
    prefix: str = ""
    template: str = "template1"
    lock: bool = True


@contextmanager
def advisory_lock(key: int) -> Iterator[None]:
    """Hold a Postgres advisory lock for the block, on a connection of its own."""
    with psycopg.connect(dbenv.maintenance_dsn(), autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (key,))  # type: ignore[arg-type]
        yield


@contextmanager
def exclusive_guard_lock() -> Iterator[None]:
    """Block every other suite's guard while this block changes shared roles or parameters."""
    with advisory_lock(GUARD_LOCK):
        yield


def serialized(function: Callable[..., Any], key: int) -> Callable[..., Any]:
    """`function`, holding the advisory lock `key` for the call. Wrapping twice adds nothing."""
    if getattr(function, "serialized", False):
        return function

    @functools.wraps(function)
    def call(*args: Any, **kwargs: Any) -> Any:
        with advisory_lock(key):
            return function(*args, **kwargs)

    call.serialized = True  # type: ignore[attr-defined]
    return call


def serialize_cluster_changes() -> None:
    """Make suites that share one cluster take turns at what they cannot do at the same time.

    `CREATE DATABASE` fails while another session reads its template, which the guard does for a
    moment. The migrations alter the same roles, and two `ALTER ROLE` at once fail with `tuple
    concurrently updated`. Tests call both through `dbenv` and `alembic.command`, so wrap those.
    """
    dbenv.create_database = serialized(dbenv.create_database, TEMPLATE_LOCK)
    command.upgrade = serialized(command.upgrade, ROLE_LOCK)
    command.downgrade = serialized(command.downgrade, ROLE_LOCK)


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
WATCHED_DATABASES = (
    "'database'",
    "pg_database db",
    "db.datname",
    "db.datacl",
    "db.datdba",
    "db.datname = ANY(%(databases)s)",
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
SELECT 'setting', coalesce(ro.rolname, 'every role'), coalesce(db.datname, 'every database'), c, ''
FROM pg_db_role_setting s LEFT JOIN pg_roles ro ON ro.oid = s.setrole
     LEFT JOIN pg_database db ON db.oid = s.setdatabase, unnest(s.setconfig) AS c
WHERE (s.setrole = 0 OR s.setrole IN (SELECT oid FROM r))
  AND (s.setdatabase = 0 OR db.datname = ANY(%(databases)s))
UNION ALL
SELECT 'database owner', datname, datdba::regrole::text, '', ''
FROM pg_database WHERE datname = ANY(%(databases)s)"""
    + "".join("\nUNION ALL" + acl_block(*block) for block in (*SHARED_ACLS, WATCHED_DATABASES))
    + "\nUNION ALL"
    + owner_block(shared=True)
    + "\nORDER BY 1, 2, 3, 4, 5"
)

DATABASE_SQL = (
    ROLES_CTE
    + acl_block(*LOCAL_ACLS[0])
    + "".join("\nUNION ALL" + acl_block(*block) for block in LOCAL_ACLS[1:])
    + "\nUNION ALL"
    + owner_block(shared=False)
    + """
UNION ALL
SELECT 'security definer', p.oid::regprocedure::text, p.proowner::regrole::text, '', ''
FROM pg_proc p WHERE p.prosecdef
UNION ALL
SELECT 'trigger state', t.tgrelid::regclass::text, t.tgenabled::text, count(*)::text, ''
FROM pg_trigger t GROUP BY t.tgrelid, t.tgenabled
ORDER BY 1, 2, 3, 4, 5"""
)


def cluster_rows(conn: psycopg.Connection, scope: Scope, databases: list[str]) -> list[Row]:
    parameters = {"roles": list(scope.roles), "databases": databases}
    return conn.execute(CLUSTER_SQL, parameters).fetchall()  # type: ignore[arg-type]


def database_rows(conn: psycopg.Connection, scope: Scope) -> list[Row]:
    return conn.execute(DATABASE_SQL, {"roles": list(scope.roles)}).fetchall()  # type: ignore[arg-type]


def acl_rows(conn: psycopg.Connection, scope: Scope) -> list[Row]:
    return cluster_rows(conn, scope, [scope.database]) + database_rows(conn, scope)


def acls(name: str) -> list[Row]:
    """One database's ACLs for the default roles. The same migrations give equal lists."""
    with psycopg.connect(f"dbname={name}") as conn:
        return database_rows(conn, Scope(ROLES, name))


def has_grant(rows: list[Row], kind: str, name: str, grantee: str, privilege: str) -> bool:
    return any(row[:4] == (kind, name, grantee, privilege) for row in rows)


def acl_changes(before: Snapshot, after: Snapshot, shown: int = 8, width: int = 240) -> str:
    """The rows each snapshot part lost and gained, cut to `shown` rows each way."""
    parts = []
    for name in sorted(before.keys() | after.keys()):
        old, new = set(before.get(name, [])), set(after.get(name, []))
        for verb, rows in (("removed", old - new), ("added", new - old)):
            if rows:
                cut = [tuple(cell[:width] for cell in row) for row in sorted(rows)[:shown]]
                more = f" (and {len(rows) - shown} more)" if len(rows) > shown else ""
                parts.append(f"{verb} in {name}: {cut}{more}")
    return "; ".join(parts)


def differs(now: Snapshot, reference: Snapshot) -> bool:
    """Whether any part `now` holds differs from the reference. Parts it lacks are not read."""
    return any(sorted(reference.get(name, [])) != sorted(rows) for name, rows in now.items())


def migrated(reference: list[Row], before: list[Row], after: list[Row]) -> list[Row]:
    """`reference` with the rows a migration removed taken out and the rows it added put in."""
    removed, added = set(before) - set(after), set(after) - set(before)
    return sorted((set(reference) - removed) | added)


def restrict(reference: Snapshot, now: Snapshot) -> Snapshot:
    return {name: reference.get(name, []) for name in now}


class AclGuard:
    """Fails the test that changes a guarded role, and the session if anything is left changed.

    `expected` is the session-start state of every watched database and the cluster, extended once
    with the migrated test database. A change is never added to it: a leak stays a difference
    until it is undone, whatever the leaking test's own outcome.
    """

    def __init__(self, scope: Scope) -> None:
        self.scope = scope
        self.connections: dict[str, psycopg.Connection] = {}
        self.databases: list[str] = []
        self.known_roles: set[str] = set()
        self.expected: Snapshot | None = None
        self.reported: Snapshot = {}

    def connection(self, database: str) -> psycopg.Connection:
        conn = self.connections.get(database)
        if conn is None or conn.closed:
            conn = psycopg.connect(f"dbname={database}", autocommit=True)
            self.connections[database] = conn
        return conn

    @contextmanager
    def reading(self) -> Iterator[psycopg.Connection]:
        """The cluster connection, with the guard lock held shared so no test perturbs it."""
        conn = self.connection("postgres")
        if self.scope.lock:
            conn.execute("SELECT pg_advisory_lock_shared(%s)", (GUARD_LOCK,))  # type: ignore[arg-type]
        try:
            yield conn
        finally:
            if self.scope.lock:
                conn.execute("SELECT pg_advisory_unlock_shared(%s)", (GUARD_LOCK,))  # type: ignore[arg-type]

    def watched(self, conn: psycopg.Connection) -> list[str]:
        """Every database a run role may connect to, except the other runs' scratch databases."""
        names = conn.execute(
            "SELECT datname FROM pg_database WHERE datallowconn AND datname <> %s ORDER BY 1",
            (self.scope.database,),
        ).fetchall()
        skipped = (self.scope.template, "template1")
        return [n for (n,) in names if n not in skipped and not n.startswith(SCRATCH_DATABASES)]

    def template_rows(self) -> list[Row]:
        """The template's guarded rows, read while no database is being copied from it."""
        with advisory_lock(TEMPLATE_LOCK):
            with psycopg.connect(f"dbname={self.scope.template}", autocommit=True) as conn:
                return database_rows(conn, self.scope)

    def forget(self, database: str) -> None:
        """Stop watching a database that no longer exists, and drop what was read from it."""
        if database in self.databases:
            self.databases.remove(database)
        conn = self.connections.pop(database, None)
        if conn:
            conn.close()
        for state in (self.expected, self.reported):
            for name in (database, f"{database}.level", f"dump {database}"):
                if state:
                    state.pop(name, None)

    def snapshot(self, full: bool = False) -> Snapshot:
        """The per-test rows, and when `full` also the template and the dump of every catalog."""
        with self.reading() as cluster:
            existing = {n for (n,) in cluster.execute("SELECT datname FROM pg_database").fetchall()}
            for database in set(self.databases) - existing:
                self.forget(database)
            names = [*self.databases, self.scope.template]
            rows: Snapshot = {"cluster": [], **{f"{name}.level": [] for name in names}}
            for row in cluster_rows(cluster, self.scope, names):
                owner = {"database": row[1], "database owner": row[1], "setting": row[2]}
                key = f"{owner.get(row[0])}.level"
                rows[key if key in rows else "cluster"].append(row)
            for database in self.databases:
                rows[database] = database_rows(self.connection(database), self.scope)
            if full:
                rows[self.scope.template] = self.template_rows()
                rows.update(fingerprint.parts(cluster, self.scope, names, self.known_roles))
        return rows

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        if session.config.option.collectonly:
            return
        with self.reading() as cluster:
            self.databases = self.watched(cluster)
            self.known_roles = {n for (n,) in cluster.execute("SELECT rolname FROM pg_roles")}
        dirty = fingerprint.unsafe_template_rows(self.template_rows(), self.scope)
        if dirty:
            raise pytest.UsageError(
                f"{self.scope.template} grants a role a right or defines a function: {dirty}"
            )
        self.expected = self.snapshot(full=True)
        self.reported = {**self.expected}

    @contextmanager
    def watching_database(self, migrate: Callable[[], None]) -> Iterator[None]:
        """Guard the test database from the moment `migrate` has made it.

        The reference is the session-start state plus what `migrate` changed, row by row. A change
        made before `migrate` is not in it, so it stays a difference and the suite fails on it.
        """
        assert self.expected is not None
        before = self.snapshot(full=True)
        migrate()
        self.databases.append(self.scope.database)
        self.connection(self.scope.database)
        after = self.snapshot(full=True)
        self.expected = self.after_migration(self.expected, before, after)
        self.reported = self.after_migration(self.reported, before, after)
        try:
            yield
            now = self.snapshot(full=True)
            assert not differs(now, self.reported), (
                f"a fixture changed the ACLs: {acl_changes(self.reported, now)}"
            )
        finally:
            self.forget(self.scope.database)

    @staticmethod
    def after_migration(state: Snapshot, before: Snapshot, after: Snapshot) -> Snapshot:
        return {
            name: migrated(state.get(name, []), before.get(name, []), rows)
            for name, rows in after.items()
        }

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_teardown(self, item: pytest.Item, nextitem: pytest.Item | None) -> Any:
        """Runs after the fixtures this teardown finished, so a leak in one is blamed here.

        A teardown that ends in a skip or an xfail still fails on a leak: the leak is the outcome.
        """
        failed = False
        try:
            return (yield)
        except (Skipped, XFailed):
            raise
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
        boundary = nextitem is None or getattr(nextitem, "module", None) is not getattr(
            item, "module", 0
        )
        now = self.snapshot(full=boundary)
        if not differs(now, self.reported):
            return None
        if not boundary:
            now = self.snapshot(full=True)
        delta = acl_changes(restrict(self.reported, now), now)
        self.reported.update(now)
        if not differs(now, self.expected):
            return None
        message = f"this test left the guarded ACLs different from the migrations: {delta}"
        if boundary:
            module = getattr(getattr(item, "module", None), "__name__", "?")
            message += (
                f". It is the last test of its module ({module}), so the change may come from "
                "the teardown of a module or session fixture it finished"
            )
        return message

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        """Runs after every fixture has torn down, so a session fixture's teardown is seen."""
        if self.expected is None:
            return
        now = self.snapshot(full=True)
        for conn in self.connections.values():
            conn.close()
        self.connections.clear()
        if differs(now, self.expected):
            reporter = session.config.pluginmanager.get_plugin("terminalreporter")
            changes = acl_changes(restrict(self.expected, now), now)
            line = f"ACL guard: after every fixture tore down, the ACLs differ: {changes}"
            if reporter:
                reporter.write_line(line, red=True)
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
