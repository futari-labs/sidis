import asyncio
import os
from collections import defaultdict
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.constants import START
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from sidis.crashpoints import ENV_VAR, crashpoint
from sidis.db.engine import psycopg_conninfo


class CrashPointSaver(AsyncPostgresSaver):
    """Test-only: fires `after_input_checkpoint` once the run's `__start__` writes are saved.

    LangGraph saves those writes and the run's first loop checkpoint concurrently.
    """

    def __init__(self, conn: AsyncConnectionPool) -> None:
        super().__init__(conn)
        self._writes_saved: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await super().aput_writes(config, writes, task_id, task_path)
        self._writes_saved[config["configurable"]["checkpoint_id"]].set()

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        parent_id = config["configurable"].get("checkpoint_id")
        if metadata.get("source") == "loop" and START in new_versions:
            await self._writes_saved[parent_id].wait()
            crashpoint("after_input_checkpoint", checkpoint["channel_values"].get("update_id"))
        self._writes_saved.pop(parent_id, None)
        return await super().aput(config, checkpoint, metadata, new_versions)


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
        saver = CrashPointSaver(pool) if os.environ.get(ENV_VAR) else AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
