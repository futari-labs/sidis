"""`sidis_admin`: the read-only operator bot sees two views' columns and writes nothing."""

from collections.abc import Callable

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.session import Role
from tests.invariants.test_inv2_write_boundary import (
    ALL_TABLES,
    INSUFFICIENT_PRIVILEGE,
    first_column,
)

Sessions = Callable[[Role], async_sessionmaker]
READ_ONLY = "25006"

READABLE = (
    "SELECT learner_key, severity, status, created_at FROM escalation_item",
    "SELECT created_at FROM conversation_turn",
    "SELECT count(*) FROM conversation_turn WHERE created_at > now() - interval '1 day'",
)
UNREADABLE = (
    "SELECT * FROM escalation_item",
    "SELECT source FROM escalation_item",
    "SELECT session_id FROM conversation_turn",
    "SELECT * FROM conversation_turn",
    "SELECT * FROM identity.identity_map",
    "SELECT * FROM raw.turn_text",
    "SELECT * FROM langgraph.checkpoints",
    "SELECT * FROM learner",
    "SELECT * FROM consent_record",
)


async def sqlstate(sessions: async_sessionmaker, sql: str, *, read_write: bool = False) -> str:
    try:
        async with sessions.begin() as session:
            if read_write:
                await session.execute(text("SET TRANSACTION READ WRITE"))
            await session.execute(text(sql))
    except DBAPIError as error:
        return str(getattr(error.orig, "sqlstate", None))
    return "ok"


@pytest.mark.parametrize("sql", READABLE)
async def test_the_admin_role_reads_the_columns_its_two_views_select(
    role_sessions: Sessions, sql: str
) -> None:
    assert await sqlstate(role_sessions(Role.ADMIN), sql) == "ok"


@pytest.mark.parametrize("sql", UNREADABLE)
async def test_the_admin_role_reads_nothing_else(role_sessions: Sessions, sql: str) -> None:
    assert await sqlstate(role_sessions(Role.ADMIN), sql) == INSUFFICIENT_PRIVILEGE


@pytest.mark.parametrize("table", ALL_TABLES)
async def test_the_admin_role_cannot_write_even_with_read_only_switched_off(
    role_sessions: Sessions, table: str
) -> None:
    column = first_column(table)
    admin = role_sessions(Role.ADMIN)
    for statement in (
        f"INSERT INTO {table} DEFAULT VALUES",
        f"UPDATE {table} SET {column} = {column}",
        f"DELETE FROM {table}",
        f"TRUNCATE {table}",
    ):
        assert await sqlstate(admin, statement, read_write=True) == INSUFFICIENT_PRIVILEGE


async def test_a_default_admin_transaction_is_read_only(role_sessions: Sessions) -> None:
    admin = role_sessions(Role.ADMIN)
    assert await sqlstate(admin, "UPDATE escalation_item SET status = status") == READ_ONLY
