from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.models import LearningChunk
from sidis.graph.state import TurnState


def make_load_state(sessions: async_sessionmaker) -> Callable[[TurnState], Awaitable[TurnState]]:
    async def load_state(state: TurnState) -> TurnState:
        async with sessions() as session:
            chunk_id = await session.scalar(
                select(LearningChunk.chunk_id).order_by(LearningChunk.sequence_no).limit(1)
            )
        return {"chunk_id": chunk_id}

    return load_state
