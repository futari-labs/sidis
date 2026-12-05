from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.constants import START
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from sidis.crashpoints import crashpoint
from sidis.db.engine import psycopg_conninfo


class Checkpointer(AsyncPostgresSaver):
    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        if metadata.get("source") == "loop" and START in new_versions:
            crashpoint("after_input_checkpoint", checkpoint["channel_values"].get("update_id"))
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
        saver = Checkpointer(pool)
        await saver.setup()
        yield saver
