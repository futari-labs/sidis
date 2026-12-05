"""One engine per database role. The role, not the code, decides what a connection may do.

`commit_engine` is imported only by `sidis.graph.commit`, `enrol_engine` only by
`sidis.admin.enrol` and `admin_engine` only by `sidis.admin.bot` (tests/invariants checks this
by AST).
"""

from enum import StrEnum

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from sidis.db.engine import make_engine

RAW_ROLE = "sidis_raw"
ADMIN_POOL_SIZE = 2
READ_ONLY_OPTIONS = "-c default_transaction_read_only=on"


class Role(StrEnum):
    """The roles that log in. `RAW_ROLE` never logs in: `commit` switches to it for one insert."""

    TUTOR = "sidis_tutor"
    COMMIT = "sidis_commit"
    ENROL = "sidis_enrol"
    GATEWAY = "sidis_gateway"
    CHECKPOINT = "sidis_checkpoint"
    EXAMINER = "sidis_examiner"
    ADMIN = "sidis_admin"


ROLE_CHECK_SQL = (
    "SELECT current_user, session_user, "
    "(SELECT bool_or(rolsuper) FROM pg_roles WHERE rolname IN (current_user, session_user))"
)


class WrongRoleError(RuntimeError):
    pass


CREDENTIAL_QUERY_KEYS = ("user", "password", "passfile", "service")


def role_url(database_url: str, role: Role, explicit: str | None = None) -> str:
    """The explicit URL, else `database_url` with its user swapped for the role and no password."""
    if explicit:
        return explicit
    base = make_url(database_url)
    url = URL.create(
        base.drivername,
        username=role.value,
        host=base.host,
        port=base.port,
        database=base.database,
        query={k: v for k, v in base.query.items() if k not in CREDENTIAL_QUERY_KEYS},
    )
    return url.render_as_string(hide_password=False)


def check_role(role: Role, row: tuple[str, str, bool] | None) -> None:
    """The login and the effective role are both `role`, and neither is a superuser."""
    if row is None or row[0] != role.value or row[1] != role.value or row[2]:
        raise WrongRoleError(f"connection is not logged in as {role.value}: refusing to run")


async def verify_role(engine: AsyncEngine, role: Role) -> None:
    async with engine.connect() as conn:
        row = (await conn.execute(text(ROLE_CHECK_SQL))).one_or_none()
    check_role(role, None if row is None else (row[0], row[1], row[2]))


def tutor_engine(url: str) -> AsyncEngine:
    return make_engine(url)


def gateway_engine(url: str) -> AsyncEngine:
    return make_engine(url)


def commit_engine(url: str) -> AsyncEngine:
    return make_engine(url)


def enrol_engine(url: str) -> AsyncEngine:
    return make_engine(url)


def admin_engine(url: str) -> AsyncEngine:
    """Every transaction on this engine is read-only, so a write raises in Postgres."""
    return make_engine(
        url,
        pool_size=ADMIN_POOL_SIZE,
        max_overflow=0,
        connect_args={"options": READ_ONLY_OPTIONS},
    )
