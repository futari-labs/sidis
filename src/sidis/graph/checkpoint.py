from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from sidis.db.engine import psycopg_conninfo
from sidis.db.session import ROLE_CHECK_SQL, Role, check_role


@asynccontextmanager
async def open_checkpointer(database_url: str) -> AsyncIterator[AsyncPostgresSaver]:
    async with AsyncConnectionPool(
        psycopg_conninfo(database_url),
        max_size=10,
        open=False,
        check=AsyncConnectionPool.check_connection,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": "-c search_path=langgraph",
        },
    ) as pool:
        async with pool.connection() as conn:
            row = await (await conn.execute(ROLE_CHECK_SQL)).fetchone()  # type: ignore[arg-type]
        check_role(Role.CHECKPOINT, None if row is None else tuple(row.values()))  # type: ignore[arg-type]
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
