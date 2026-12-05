from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.models import ConsentRecord
from sidis.db.models.records import ConsentRecordData
from sidis.db.rules import consent_allows_service

# Guardian consent and age checks are an open decision (docs/plan.md), so no guardian is required.
GUARDIAN_REQUIRED = False


async def has_active_consent(sessions: async_sessionmaker, learner_key: str, now: datetime) -> bool:
    async with sessions() as session:
        rows = await session.scalars(
            select(ConsentRecord).where(ConsentRecord.learner_key == learner_key)
        )
        records = [
            ConsentRecordData(
                learner_key=row.learner_key,
                consent_type=row.consent_type,
                given_at=row.given_at,
                withdrawn_at=row.withdrawn_at,
            )
            for row in rows
        ]
    return not consent_allows_service(learner_key, records, now, GUARDIAN_REQUIRED)
