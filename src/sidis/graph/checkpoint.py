import asyncio
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.constants import START
from psycopg.errors import UndefinedTable
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from sidis.crashpoints import ENV_VAR, crashpoint
from sidis.db.engine import psycopg_conninfo
from sidis.db.session import ROLE_CHECK_SQL, Role, check_role

SEARCH_PATH = "-c search_path=langgraph"
POOL_SIZE = 10
LATEST_MIGRATION = len(PostgresSaver.MIGRATIONS) - 1
CHECKPOINT_TABLE_VERBS = {
    "checkpoint_migrations": ("SELECT",),
    "checkpoints": ("SELECT", "INSERT", "UPDATE", "DELETE"),
    "checkpoint_writes": ("SELECT", "INSERT", "UPDATE", "DELETE"),
    "checkpoint_blobs": ("SELECT", "INSERT", "DELETE"),
}
"""The verbs each table's statements need, from `langgraph.checkpoint.postgres` and the pruner.

`checkpoints` and `checkpoint_writes` are upserted with `ON CONFLICT DO UPDATE`, and
`checkpoint_blobs` with `DO NOTHING`. `checkpoint_migrations` is only read by the readiness check.
"""
CHECKPOINT_GRANTS_SQL = (
    "REVOKE ALL ON ALL TABLES IN SCHEMA langgraph FROM sidis_checkpoint",
    *(
        f"GRANT {', '.join(verbs)} ON langgraph.{table} TO sidis_checkpoint"
        for table, verbs in CHECKPOINT_TABLE_VERBS.items()
    ),
)


class CheckpointerNotReady(RuntimeError):
    pass


def setup_checkpointer(owner_url: str) -> None:
    """Create or upgrade the checkpointer tables as the owner, then grant `sidis_checkpoint` DML.

    Run at deploy time after `alembic upgrade head`. Safe to rerun.
    """
    with psycopg.connect(
        psycopg_conninfo(owner_url),
        autocommit=True,
        row_factory=dict_row,  # type: ignore[arg-type]
        options=SEARCH_PATH,
    ) as conn:
        PostgresSaver(conn).setup()
        for statement in CHECKPOINT_GRANTS_SQL:
            conn.execute(statement)  # type: ignore[arg-type]


class CrashPointSaver(AsyncPostgresSaver):
    """Test-only: fires `after_input_checkpoint` once the run's `__start__` writes are saved.

    LangGraph saves those writes and the run's first loop checkpoint concurrently.
    A resumed run finds its writes already saved and calls no `aput_writes`.
    """

    def __init__(self, conn: AsyncConnectionPool) -> None:
        super().__init__(conn)
        self._writes_saved: dict[str, asyncio.Event] = {}

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        checkpoint_id = config["configurable"]["checkpoint_id"]
        saved = self._writes_saved.setdefault(checkpoint_id, asyncio.Event())
        try:
            await super().aput_writes(config, writes, task_id, task_path)
        finally:
            saved.set()

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        parent_id = config["configurable"].get("checkpoint_id")
        if metadata.get("source") == "loop" and START in new_versions:
            if saved := self._writes_saved.get(parent_id):
                await saved.wait()
            crashpoint("after_input_checkpoint", checkpoint["channel_values"].get("update_id"))
        self._writes_saved.pop(parent_id, None)
        return await super().aput(config, checkpoint, metadata, new_versions)


@asynccontextmanager
async def open_checkpointer(database_url: str) -> AsyncIterator[AsyncPostgresSaver]:
    """The checkpointer on `sidis_checkpoint`, which cannot create tables.

    It refuses to start unless `setup_checkpointer` has already run.
    """
    async with AsyncConnectionPool(
        psycopg_conninfo(database_url),
        max_size=POOL_SIZE,
        open=False,
        check=AsyncConnectionPool.check_connection,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": SEARCH_PATH,
        },
    ) as pool:
        async with pool.connection() as conn:
            row = await (await conn.execute(ROLE_CHECK_SQL)).fetchone()  # type: ignore[arg-type]
            check_role(Role.CHECKPOINT, None if row is None else tuple(row.values()))  # type: ignore[arg-type]
            await _require_current_tables(conn)
        yield CrashPointSaver(pool) if os.environ.get(ENV_VAR) else AsyncPostgresSaver(pool)


async def _require_current_tables(conn: psycopg.AsyncConnection) -> None:
    try:
        cursor = await conn.execute("SELECT max(v) AS v FROM checkpoint_migrations")  # type: ignore[arg-type]
        row = await cursor.fetchone()
    except UndefinedTable:
        row = None
    if row is None or row["v"] != LATEST_MIGRATION:  # type: ignore[call-overload]
        raise CheckpointerNotReady(
            "the checkpointer tables are missing or behind: run `sidis setup-checkpointer` "
            "as the database owner, then start the bot again"
        )
