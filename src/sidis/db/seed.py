from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.models import LearningChunk

SYNTHETIC_CHUNK_ID = "synthetic-chunk-1"
SYNTHETIC_RUBRIC_VERSION = "synthetic-0"


async def seed_synthetic_chunk(sessions: async_sessionmaker) -> str:
    async with sessions.begin() as session:
        await session.execute(
            insert(LearningChunk)
            .values(
                chunk_id=SYNTHETIC_CHUNK_ID,
                objective_id="synthetic-objective",
                rubric_version=SYNTHETIC_RUBRIC_VERSION,
                rubric_criteria_json={},
                sequence_no=1,
                approved_resource_refs=[],
            )
            .on_conflict_do_nothing()
        )
    return SYNTHETIC_CHUNK_ID
