"""One engine per database role. The role, not the code, decides what a connection may do.

`commit_engine` is imported only by `sidis.graph.commit` and `enrol_engine` only by
`sidis.admin.enrol` (tests/invariants checks this by AST).
"""

from enum import StrEnum

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from sidis.db.engine import make_engine


class Role(StrEnum):
    TUTOR = "sidis_tutor"
    COMMIT = "sidis_commit"
    ENROL = "sidis_enrol"
    GATEWAY = "sidis_gateway"
    CHECKPOINT = "sidis_checkpoint"
    EXAMINER = "sidis_examiner"


ROLE_CHECK_SQL = "SELECT current_user, (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"


class WrongRoleError(RuntimeError):
    pass


def role_url(database_url: str, role: Role, explicit: str | None = None) -> str:
    """The explicit URL, else `database_url` with its user swapped for the role and no password."""
    if explicit:
        return explicit
    url = make_url(database_url).set(username=role.value, password=None)
    return url.render_as_string(hide_password=False)


def check_role(role: Role, row: tuple[str, bool] | None) -> None:
    if row is None or row[0] != role.value or row[1]:
        raise WrongRoleError(f"connection is not {role.value}: refusing to run")


async def verify_role(engine: AsyncEngine, role: Role) -> None:
    async with engine.connect() as conn:
        row = (await conn.execute(text(ROLE_CHECK_SQL))).one_or_none()
    check_role(role, None if row is None else (row[0], row[1]))


def tutor_engine(url: str) -> AsyncEngine:
    return make_engine(url)


def gateway_engine(url: str) -> AsyncEngine:
    return make_engine(url)


def commit_engine(url: str) -> AsyncEngine:
    return make_engine(url)


def enrol_engine(url: str) -> AsyncEngine:
    return make_engine(url)
