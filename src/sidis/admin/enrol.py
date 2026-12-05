import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.engine import make_sessions
from sidis.db.keys import LearnerKind, learner_kind
from sidis.db.models import ConsentRecord, ConsentType, IdentityMap, Learner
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


TESTER_CONSENT_VERSION = "tester"
TESTER_RECORDED_BY = "enrol-testers"


@dataclass(frozen=True)
class TesterSync:
    created: tuple[str, ...] = ()
    reactivated: tuple[str, ...] = ()
    revoked: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.created or self.reactivated or self.revoked)


def _tester_consent(learner_key: str, now: datetime) -> ConsentRecord:
    return ConsentRecord(
        consent_id=uuid.uuid4(),
        learner_key=learner_key,
        consent_type=ConsentType.LEARNER,
        consent_version=TESTER_CONSENT_VERSION,
        given_at=now,
        recorded_by=TESTER_RECORDED_BY,
    )


async def sync_testers(
    sessions: async_sessionmaker, admin_telegram_ids: frozenset[int]
) -> TesterSync:
    """Bring tester enrolments in line with ADMIN_TELEGRAM_IDS. Only listed IDs are ever enrolled.

    A listed ID whose tester mapping was revoked gets the same learner back with a new consent
    record, so the withdrawn record stays as history.
    """
    tester_prefix = LearnerKind.TESTER.value
    now = datetime.now(UTC)
    created: list[str] = []
    reactivated: list[str] = []
    revoked: list[str] = []
    async with sessions.begin() as session:
        mappings = {
            row.telegram_user_id: row
            for row in await session.scalars(select(IdentityMap).with_for_update())
        }
        for tg_id in sorted(admin_telegram_ids):
            mapping = mappings.get(tg_id)
            if mapping is None:
                key = f"{tester_prefix}{secrets.token_hex(4)}"
                session.add(Learner(learner_key=key))
                await session.flush()
                session.add(IdentityMap(telegram_user_id=tg_id, learner_key=key))
                session.add(_tester_consent(key, now))
                created.append(key)
            elif not mapping.learner_key.startswith(tester_prefix):
                raise ValueError("a listed Telegram ID is already enrolled as a non-tester")
            elif mapping.revoked_at is not None:
                mapping.revoked_at = None
                session.add(_tester_consent(mapping.learner_key, now))
                reactivated.append(mapping.learner_key)
        for tg_id, mapping in mappings.items():
            is_stale = tg_id not in admin_telegram_ids and mapping.revoked_at is None
            if is_stale and mapping.learner_key.startswith(tester_prefix):
                mapping.revoked_at = now
                await session.execute(
                    update(ConsentRecord)
                    .where(
                        ConsentRecord.learner_key == mapping.learner_key,
                        ConsentRecord.recorded_by == TESTER_RECORDED_BY,
                        ConsentRecord.withdrawn_at.is_(None),
                    )
                    .values(withdrawn_at=now)
                )
                revoked.append(mapping.learner_key)
    return TesterSync(tuple(created), tuple(reactivated), tuple(revoked))
