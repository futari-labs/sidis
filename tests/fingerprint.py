"""A full dump of everything that decides what a guarded role may do, to compare as text.

The per-test rows in `tests/acl.py` name each catalog they read. This module is the backstop for
a catalog they do not name: it compares what the PostgreSQL dump tools print, so rules, row-level
security and policies, disabled triggers, replica identity, event triggers, publications,
subscriptions, function bodies, `search_path` settings and role attributes all show up as text
that changed.

- `pg_dumpall --globals-only`, cut to the guarded roles, the roles they are members of, and every
  role created during the run that is named like them, can log in or is a superuser. Each
  password hash becomes a digest and is never printed.
- `pg_dump --schema-only --create` of every watched database, the template included, split into
  one block per object. The test database's name is replaced, so the dump does not depend on it.
  A grant to a role outside that set is left out.
- `pg_file_settings`, for the entries `ALTER SYSTEM` writes.
"""

import hashlib
import re
import subprocess
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import psycopg

if TYPE_CHECKING:
    from tests.acl import Scope

Row = tuple[str, ...]

IDENTIFIER = re.compile(r'"((?:[^"]|"")+)"|([A-Za-z_][A-Za-z0-9_$]*)')
MEMBERSHIP = re.compile(r"^GRANT (\S+) TO (\S+?)[ ;]")
PASSWORD = re.compile(r"PASSWORD '([^']*)'")
POWERFUL = re.compile(r"\b(SUPERUSER|LOGIN)\b")
GRANTS = ("GRANT ", "REVOKE ", "ALTER DEFAULT PRIVILEGES ")
AUTO_CONF = "postgresql.auto.conf"
TEST_DATABASE = "<test database>"


def run(*command: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"{command[0]} failed: {done.stderr.strip()}")
    return done.stdout


def names_in(line: str) -> set[str]:
    return {(quoted or plain).replace('""', '"') for quoted, plain in IDENTIFIER.findall(line)}


def hide_passwords(dump: str) -> str:
    def digest(match: re.Match[str]) -> str:
        return f"PASSWORD '<sha256 {hashlib.sha256(match[1].encode()).hexdigest()[:16]}>'"

    return PASSWORD.sub(digest, dump)


def role_rows(dump: str, scope: "Scope", known: set[str]) -> tuple[list[Row], set[str]]:
    """The statements of a `pg_dumpall --globals-only` that concern a role a test could misuse.

    A role `known` before the run counts only when the scope names it. Any other role counts when
    its name starts with the scope's prefix, or it can log in or is a superuser. So does every
    role such a role is a member of, since it inherits what that role may do. Returns the
    statements and those roles, whose grants `schema_rows` keeps.
    """
    text = hide_passwords(dump).replace(scope.database, TEST_DATABASE)
    lines = [line for line in text.splitlines() if line and not line.startswith(("--", "\\"))]
    watched = set(scope.roles)
    memberships: list[tuple[str, str]] = []
    for line in lines:
        if line.startswith("ALTER ROLE ") and " WITH " in line:
            name = next(iter(names_in(line.removeprefix("ALTER ROLE ").split(" WITH ")[0])))
            prefixed = scope.prefix and name.startswith(scope.prefix)
            if name not in known and (prefixed or POWERFUL.search(line)):
                watched.add(name)
        elif granted := MEMBERSHIP.match(line):
            role, member = (next(iter(names_in(part))) for part in granted.groups())
            memberships.append((role, member))
    while more := {role for role, member in memberships if member in watched} - watched:
        watched |= more
    rows = [
        (line,) for line in lines if names_in(line) & watched or line.startswith("ALTER ROLE ALL")
    ]
    return rows, watched


def schema_rows(dump: str, database: str, roles: set[str]) -> list[Row]:
    """One row per object of a `pg_dump --schema-only --create`, without comments or tokens.

    A grant is kept when it names PUBLIC or one of `roles`: a right given to any other role is
    not one a guarded role holds.
    """
    blocks: list[list[str]] = [[]]
    for line in dump.replace(database, TEST_DATABASE).splitlines():
        if line.startswith("-- Name:"):
            blocks.append([line])
        elif not line or line.startswith(("--", "\\restrict", "\\unrestrict")):
            continue
        elif line.startswith(GRANTS) and not names_in(line) & {"PUBLIC", *roles}:
            continue
        else:
            blocks[-1].append(line)
    return [("\n".join(block),) for block in blocks if block]


def auto_conf_rows(settings: Iterable[tuple[str, str, str]]) -> list[Row]:
    """The `(name, value)` pairs that `ALTER SYSTEM` wrote, from `pg_file_settings` rows."""
    return sorted((name, str(value)) for name, value, file in settings if file.endswith(AUTO_CONF))


def parts(
    cluster: psycopg.Connection, scope: "Scope", databases: list[str], known: set[str]
) -> dict[str, list[Row]]:
    """The full fingerprint, one part per dump, with the dumps running in parallel."""
    from tests.acl import TEMPLATE_LOCK, advisory_lock

    def dump(database: str) -> str:
        command = ("pg_dump", "--schema-only", "--create", database)
        if database != scope.template:
            return run(*command)
        with advisory_lock(TEMPLATE_LOCK):
            return run(*command)

    with ThreadPoolExecutor(len(databases) + 1) as pool:
        globals_dump = pool.submit(run, "pg_dumpall", "--globals-only", "--database=postgres")
        dumps = {name: pool.submit(dump, name) for name in databases}
        settings = cluster.execute(
            "SELECT name, setting, sourcefile FROM pg_file_settings WHERE sourcefile IS NOT NULL"
        ).fetchall()
        rows, roles = role_rows(globals_dump.result(), scope, known)
        result = {
            "dump globals": rows,
            "dump settings": auto_conf_rows(settings),  # type: ignore[arg-type]
        }
        for name, future in dumps.items():
            result[f"dump {name}"] = schema_rows(future.result(), scope.database, roles)
    return result


def unsafe_template_rows(rows: list[Row], scope: "Scope") -> list[Row]:
    """What a template must not hold: a function that runs as its owner, or a grant to a role."""
    return [
        row
        for row in rows
        if row[0] == "security definer" or any(role in " ".join(row) for role in scope.roles)
    ]
