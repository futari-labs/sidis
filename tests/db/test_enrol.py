import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS, enrol_synthetic, revoke_identity
from sidis.db.keys import LearnerKind, learner_kind
from sidis.db.models import IdentityMap, Learner, LearningChunk
from sidis.db.seed import SYNTHETIC_RUBRIC_VERSION, seed_synthetic_chunk


def test_learner_kind_parses_prefix() -> None:
    assert learner_kind("syn_ab12") is LearnerKind.SYNTHETIC


@pytest.mark.parametrize("key", ["ab12", "syn_", "stu_ab12"])
def test_learner_kind_rejects_unknown_prefix(key: str) -> None:
    with pytest.raises(ValueError):
        learner_kind(key)


async def test_enrol_synthetic_writes_learner_and_identity(sessions: async_sessionmaker) -> None:
    enrolment = await enrol_synthetic(sessions)
    assert learner_kind(enrolment.learner_key) is LearnerKind.SYNTHETIC
    assert enrolment.telegram_user_id in SYNTHETIC_TELEGRAM_IDS
    async with sessions() as session:
        assert await session.get(Learner, enrolment.learner_key) is not None
        identity = await session.get(IdentityMap, enrolment.telegram_user_id)
        assert identity is not None
        assert identity.learner_key == enrolment.learner_key
        assert identity.revoked_at is None


async def test_enrol_rejects_ids_outside_synthetic_range(sessions: async_sessionmaker) -> None:
    with pytest.raises(ValueError):
        await enrol_synthetic(sessions, telegram_user_id=123456789)


async def test_enrol_rejects_non_synthetic_key(sessions: async_sessionmaker) -> None:
    with pytest.raises(ValueError):
        await enrol_synthetic(sessions, learner_key="stu_1234")


async def test_revoke_sets_revoked_at(sessions: async_sessionmaker) -> None:
    enrolment = await enrol_synthetic(sessions)
    await revoke_identity(sessions, enrolment.telegram_user_id)
    async with sessions() as session:
        identity = await session.get(IdentityMap, enrolment.telegram_user_id)
        assert identity is not None
        assert identity.revoked_at is not None


async def test_seed_chunk_is_idempotent_with_empty_rubric(sessions: async_sessionmaker) -> None:
    await seed_synthetic_chunk(sessions)
    await seed_synthetic_chunk(sessions)
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(LearningChunk)) == 1
        chunk = await session.scalar(select(LearningChunk))
    assert chunk is not None
    assert chunk.rubric_version == SYNTHETIC_RUBRIC_VERSION
    assert chunk.rubric_criteria_json == {}


async def test_only_one_open_session_per_learner(sessions: async_sessionmaker) -> None:
    enrolment = await enrol_synthetic(sessions)
    insert = text("INSERT INTO session (session_id, learner_key) VALUES (gen_random_uuid(), :k)")
    async with sessions.begin() as session:
        await session.execute(insert, {"k": enrolment.learner_key})
    with pytest.raises(IntegrityError):
        async with sessions.begin() as session:
            await session.execute(insert, {"k": enrolment.learner_key})
