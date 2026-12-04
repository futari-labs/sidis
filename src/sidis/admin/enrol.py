import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.keys import LearnerKind, learner_kind
from sidis.db.models import ConsentRecord, ConsentType, IdentityMap, Learner

SYNTHETIC_TELEGRAM_IDS = range(10_000_000_000_000, 10_000_001_000_000)


@dataclass(frozen=True)
class Enrolment:
    learner_key: str
    telegram_user_id: int


async def enrol_synthetic(
    sessions: async_sessionmaker,
    learner_key: str | None = None,
    telegram_user_id: int | None = None,
) -> Enrolment:
    key = learner_key or f"{LearnerKind.SYNTHETIC.value}{secrets.token_hex(4)}"
    if learner_kind(key) is not LearnerKind.SYNTHETIC:
        raise ValueError("enrol_synthetic enrols synthetic learners only")
    tg_id = telegram_user_id or SYNTHETIC_TELEGRAM_IDS.start + secrets.randbelow(
        len(SYNTHETIC_TELEGRAM_IDS)
    )
    if tg_id not in SYNTHETIC_TELEGRAM_IDS:
        raise ValueError("telegram_user_id is outside the synthetic range")
    async with sessions.begin() as session:
        session.add(Learner(learner_key=key))
        await session.flush()
        session.add(IdentityMap(telegram_user_id=tg_id, learner_key=key))
        session.add(
            ConsentRecord(
                consent_id=uuid.uuid4(),
                learner_key=key,
                consent_type=ConsentType.LEARNER,
                consent_version="synthetic",
                given_at=datetime.now(UTC),
                recorded_by="enrol-synthetic",
            )
        )
    return Enrolment(key, tg_id)


async def revoke_identity(sessions: async_sessionmaker, telegram_user_id: int) -> None:
    async with sessions.begin() as session:
        await session.execute(
            update(IdentityMap)
            .where(IdentityMap.telegram_user_id == telegram_user_id)
            .values(revoked_at=datetime.now(UTC))
        )
