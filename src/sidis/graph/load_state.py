import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sidis.db.models import (
    CompetenceStatus,
    ConversationTurn,
    LearnerChunkState,
    LearningChunk,
    TurnCategory,
    TurnRole,
    TurnStatus,
)
from sidis.graph.state import TurnState


def make_load_state(
    sessions: async_sessionmaker, probe_write: bool = False
) -> Callable[[TurnState], Awaitable[TurnState]]:
    """Reads learner state from Postgres on every turn, so a checkpoint never supplies it.

    A learner with no state row for the chunk has no evidence: NOT_ASSESSED with a NULL level.
    `probe_write` is test-only: it tries a write that the tutor role must refuse.
    """

    async def load_state(state: TurnState) -> TurnState:
        async with sessions() as session:
            chunk_id = await session.scalar(
                select(LearningChunk.chunk_id).order_by(LearningChunk.sequence_no).limit(1)
            )
            row = (
                await session.execute(
                    select(
                        LearnerChunkState.competence_status, LearnerChunkState.competence_level
                    ).where(
                        LearnerChunkState.learner_key == state["learner_key"],
                        LearnerChunkState.chunk_id == chunk_id,
                    )
                )
            ).one_or_none()
            if probe_write:
                await _attempt_write(session, state, chunk_id)
        status, level = row if row else (CompetenceStatus.NOT_ASSESSED, None)
        return {
            "chunk_id": chunk_id,
            "competence_status": CompetenceStatus(status).value,
            "competence_level": level,
        }

    return load_state


async def _attempt_write(session: AsyncSession, state: TurnState, chunk_id: str | None) -> None:
    session.add(
        ConversationTurn(
            turn_id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            chunk_id=chunk_id,
            role=TurnRole.LEARNER,
            turn_status=TurnStatus.DELIVERED,
            turn_category=TurnCategory.TECHNICAL,
            pedagogically_relevant=False,
            content_ref="probe",
        )
    )
    await session.flush()
