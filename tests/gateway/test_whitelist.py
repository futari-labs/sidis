from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import enrol_synthetic, sync_testers
from sidis.db.models import ConsentRecord
from sidis.gateway.identity import active_learner_key
from sidis.gateway.whitelist import Refusal, Whitelist
from tests.tester.ids import X


async def test_a_listed_tester_with_consent_is_served(sessions: async_sessionmaker) -> None:
    await sync_testers(sessions, frozenset({X}))
    key = await active_learner_key(sessions, X)
    assert key is not None
    assert await Whitelist(sessions, frozenset({X})).check(key, X) is None


async def test_a_tester_removed_from_the_list_is_refused(sessions: async_sessionmaker) -> None:
    await sync_testers(sessions, frozenset({X}))
    key = await active_learner_key(sessions, X)
    assert key is not None
    assert await Whitelist(sessions, frozenset()).check(key, X) is Refusal.UNLISTED_TESTER


async def test_a_learner_without_consent_is_refused(sessions: async_sessionmaker) -> None:
    student = await enrol_synthetic(sessions)
    async with sessions.begin() as session:
        await session.execute(
            update(ConsentRecord)
            .where(ConsentRecord.learner_key == student.learner_key)
            .values(withdrawn_at=datetime.now(UTC))
        )
    whitelist = Whitelist(sessions)
    assert await whitelist.check(student.learner_key, student.telegram_user_id) is (
        Refusal.NO_CONSENT
    )


async def test_a_consented_learner_who_is_not_a_tester_is_served(
    sessions: async_sessionmaker,
) -> None:
    student = await enrol_synthetic(sessions)
    assert await Whitelist(sessions).check(student.learner_key, student.telegram_user_id) is None
