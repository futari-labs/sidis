from datetime import UTC, datetime, timedelta

import pytest
import redis.asyncio as aioredis
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import Enrolment, enrol_synthetic, revoke_identity
from sidis.db.models import ConsentRecord, ConsentType
from sidis.gateway.consent import has_active_consent
from sidis.gateway.ratelimit import RateLimiter
from tests.conftest import REDIS_PREFIX
from tests.gateway.test_gateway import RATE_LIMIT, Rig, rig  # noqa: F401


async def withdraw(sessions: async_sessionmaker, learner_key: str, at: datetime) -> None:
    async with sessions.begin() as session:
        await session.execute(
            update(ConsentRecord)
            .where(ConsentRecord.learner_key == learner_key)
            .values(given_at=at - timedelta(days=30), withdrawn_at=at)
        )


async def drop_consent(sessions: async_sessionmaker, learner_key: str) -> None:
    async with sessions.begin() as session:
        await session.execute(delete(ConsentRecord).where(ConsentRecord.learner_key == learner_key))


def assert_nothing_served(rig: Rig) -> None:  # noqa: F811
    assert rig.fake.calls == []
    assert rig.notified == []


async def assert_empty_inbox(rig: Rig) -> None:  # noqa: F811
    assert await rig.inbox.learners() == []


async def test_active_consent_produces_one_inbox_entry_and_one_run(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
) -> None:
    learner = await enrol_synthetic(sessions)
    await rig.feed(1, learner.telegram_user_id)
    assert [e.update_id for e in await rig.inbox.entries(learner.learner_key)] == [1]
    assert rig.notified == [learner.learner_key]


async def test_no_consent_produces_no_inbox_entry_and_no_run(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
) -> None:
    learner = await enrol_synthetic(sessions)
    await drop_consent(sessions, learner.learner_key)
    await rig.feed(1, learner.telegram_user_id)
    assert_nothing_served(rig)
    await assert_empty_inbox(rig)


async def test_withdrawn_consent_produces_no_inbox_entry_and_no_run(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
) -> None:
    learner = await enrol_synthetic(sessions)
    await withdraw(sessions, learner.learner_key, datetime.now(UTC) - timedelta(days=1))
    await rig.feed(1, learner.telegram_user_id)
    assert_nothing_served(rig)
    await assert_empty_inbox(rig)


async def test_consent_withdrawn_between_messages_stops_service_at_once(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
) -> None:
    learner = await enrol_synthetic(sessions)
    await rig.feed(1, learner.telegram_user_id)
    await withdraw(sessions, learner.learner_key, datetime.now(UTC))
    await rig.feed(2, learner.telegram_user_id)
    assert [e.update_id for e in await rig.inbox.entries(learner.learner_key)] == [1]


async def test_revoked_mapping_with_active_consent_produces_no_inbox_entry(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
) -> None:
    learner = await enrol_synthetic(sessions)
    await revoke_identity(sessions, learner.telegram_user_id)
    await rig.feed(1, learner.telegram_user_id)
    assert_nothing_served(rig)
    await assert_empty_inbox(rig)


async def test_message_over_the_limit_produces_no_inbox_entry_and_no_run(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
) -> None:
    learner = await enrol_synthetic(sessions)
    for update_id in range(1, RATE_LIMIT + 3):
        await rig.feed(update_id, learner.telegram_user_id)
    entries = await rig.inbox.entries(learner.learner_key)
    assert [e.update_id for e in entries] == list(range(1, RATE_LIMIT + 1))
    assert rig.notified == [learner.learner_key] * RATE_LIMIT


async def test_refused_learner_does_not_use_up_anothers_limit(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
) -> None:
    noisy, quiet = await enrol_synthetic(sessions), await enrol_synthetic(sessions)
    for update_id in range(1, RATE_LIMIT + 3):
        await rig.feed(update_id, noisy.telegram_user_id)
    await rig.feed(100, quiet.telegram_user_id)
    assert [e.update_id for e in await rig.inbox.entries(quiet.learner_key)] == [100]


async def test_refusals_log_a_hash_and_never_the_telegram_id(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    learner = await enrol_synthetic(sessions)
    await drop_consent(sessions, learner.learner_key)
    await rig.feed(1, learner.telegram_user_id)
    assert "refused no_consent sender=" in caplog.text
    assert str(learner.telegram_user_id) not in caplog.text


async def test_consent_of_another_learner_does_not_serve_this_one(
    sessions: async_sessionmaker,
) -> None:
    a, b = await enrol_synthetic(sessions), await enrol_synthetic(sessions)
    await drop_consent(sessions, b.learner_key)
    now = datetime.now(UTC)
    assert await has_active_consent(sessions, a.learner_key, now)
    assert not await has_active_consent(sessions, b.learner_key, now)


async def test_only_a_learner_consent_counts(sessions: async_sessionmaker) -> None:
    learner: Enrolment = await enrol_synthetic(sessions)
    async with sessions.begin() as session:
        await session.execute(
            update(ConsentRecord)
            .where(ConsentRecord.learner_key == learner.learner_key)
            .values(consent_type=ConsentType.GUARDIAN)
        )
    assert not await has_active_consent(sessions, learner.learner_key, datetime.now(UTC))


async def test_rate_limit_keys_carry_the_prefix_and_expire(redis_client: aioredis.Redis) -> None:
    limiter = RateLimiter(redis_client, REDIS_PREFIX, 2)
    assert [await limiter.allow("syn_x") for _ in range(3)] == [True, True, False]
    keys = [key async for key in redis_client.scan_iter(f"{REDIS_PREFIX}rate:*")]
    assert keys == [f"{REDIS_PREFIX}rate:syn_x"]
    assert 0 < await redis_client.ttl(keys[0]) <= 60
