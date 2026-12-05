import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.engine import make_sessions
from sidis.db.keys import LearnerKind, learner_kind
from sidis.db.models import IdentityMap, Learner
from sidis.db.session import Role, enrol_engine, verify_role

SYNTHETIC_TELEGRAM_IDS = range(10_000_000_000_000, 10_000_001_000_000)


@dataclass(frozen=True)
class Enrolment:
    learner_key: str
    telegram_user_id: int


@asynccontextmanager
async def open_enrol_sessions(database_url: str) -> AsyncIterator[async_sessionmaker]:
    """Sessions on the one `sidis_enrol` engine, the only one in the program."""
    engine = enrol_engine(database_url)
    try:
        await verify_role(engine, Role.ENROL)
        yield make_sessions(engine)
    finally:
        await engine.dispose()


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
    return Enrolment(key, tg_id)


async def revoke_identity(sessions: async_sessionmaker, telegram_user_id: int) -> None:
    async with sessions.begin() as session:
        await session.execute(
            update(IdentityMap)
            .where(IdentityMap.telegram_user_id == telegram_user_id)
            .values(revoked_at=datetime.now(UTC))
        )
