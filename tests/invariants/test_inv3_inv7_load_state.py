"""Invariant 3 (Postgres is the source of truth) and invariant 7 (missing evidence is NULL)."""

from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.models import (
    CompetenceStatus,
    InstructionalState,
    LearnerChunkState,
    LearnerState,
    ScaffoldingIntensity,
    ScaffoldingNeedType,
)
from sidis.db.seed import SYNTHETIC_CHUNK_ID
from tests.graph.conftest import Harness


async def loaded(harness: Harness) -> tuple[str | None, int | None]:
    assert harness.learner is not None
    config = {"configurable": {"thread_id": harness.learner.learner_key}}
    values = (await harness.graph.aget_state(config)).values
    return values["competence_status"], values["competence_level"]


async def test_a_learner_with_no_evidence_loads_as_not_assessed_with_a_null_level(
    harness: Harness,
) -> None:
    await harness.run_turn(1, "hello")
    status, level = await loaded(harness)
    assert status == CompetenceStatus.NOT_ASSESSED.value
    assert level is None


async def test_the_second_turn_loads_the_database_row_not_the_checkpoint(
    harness: Harness, sessions: async_sessionmaker
) -> None:
    assert harness.learner is not None
    await harness.run_turn(1, "hello")
    assert await loaded(harness) == (CompetenceStatus.NOT_ASSESSED.value, None)
    async with sessions.begin() as session:
        session.add(
            LearnerChunkState(
                learner_key=harness.learner.learner_key,
                chunk_id=SYNTHETIC_CHUNK_ID,
                instructional_state=InstructionalState.IN_PROGRESS,
                learner_state=LearnerState.PARTIAL,
                competence_level=2,
                competence_status=CompetenceStatus.PROVISIONAL,
                evaluation_completed=False,
                scaffolding_need_type=ScaffoldingNeedType.CONCEPTUAL,
                scaffolding_intensity=ScaffoldingIntensity.LOW,
            )
        )
    await harness.run_turn(2, "hello again")
    assert await loaded(harness) == (CompetenceStatus.PROVISIONAL.value, 2)
