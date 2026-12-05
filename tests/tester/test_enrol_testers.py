import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import enrol_synthetic, sync_testers
from sidis.db.models import ConsentRecord, ConsentType, IdentityMap
from tests.tester.ids import X, Y


async def mappings(sessions: async_sessionmaker) -> dict[int, IdentityMap]:
    async with sessions() as session:
        return {m.telegram_user_id: m for m in await session.scalars(select(IdentityMap))}


async def consents(sessions: async_sessionmaker, learner_key: str) -> list[ConsentRecord]:
    async with sessions() as session:
        return list(
            await session.scalars(
                select(ConsentRecord)
                .where(ConsentRecord.learner_key == learner_key)
                .order_by(ConsentRecord.given_at)
            )
        )


async def test_listing_x_and_y_creates_two_tester_learners_and_a_rerun_changes_nothing(
    sessions: async_sessionmaker,
) -> None:
    first = await sync_testers(sessions, frozenset({X, Y}))
    assert len(first.created) == 2
    assert all(key.startswith("tst_") for key in first.created)
    again = await sync_testers(sessions, frozenset({X, Y}))
    assert not again.changed
    rows = await mappings(sessions)
    assert set(rows) == {X, Y}
    assert all(m.revoked_at is None for m in rows.values())
    consent = await consents(sessions, rows[X].learner_key)
    assert len(consent) == 1
    assert consent[0].consent_type is ConsentType.LEARNER
    assert consent[0].consent_version == "tester"
    assert consent[0].recorded_by == "enrol-testers"
    assert consent[0].withdrawn_at is None


async def test_removing_y_revokes_its_mapping_and_withdraws_its_consent_only(
    sessions: async_sessionmaker,
) -> None:
    await sync_testers(sessions, frozenset({X, Y}))
    rows = await mappings(sessions)
    result = await sync_testers(sessions, frozenset({X}))
    assert result.revoked == (rows[Y].learner_key,)
    after = await mappings(sessions)
    assert after[Y].revoked_at is not None
    assert after[X].revoked_at is None
    assert (await consents(sessions, rows[Y].learner_key))[0].withdrawn_at is not None
    assert (await consents(sessions, rows[X].learner_key))[0].withdrawn_at is None
    assert not (await sync_testers(sessions, frozenset({X}))).changed


async def test_relisting_a_revoked_id_reuses_the_learner_with_a_fresh_consent(
    sessions: async_sessionmaker,
) -> None:
    await sync_testers(sessions, frozenset({X}))
    key = (await mappings(sessions))[X].learner_key
    await sync_testers(sessions, frozenset())
    result = await sync_testers(sessions, frozenset({X}))
    assert result.reactivated == (key,)
    assert (await mappings(sessions))[X].revoked_at is None
    history = await consents(sessions, key)
    assert [c.withdrawn_at is not None for c in history] == [True, False]
    assert not (await sync_testers(sessions, frozenset({X}))).changed


async def test_an_empty_list_enrols_nobody(sessions: async_sessionmaker) -> None:
    assert not (await sync_testers(sessions, frozenset())).changed
    assert await mappings(sessions) == {}


async def test_only_listed_ids_are_enrolled_and_students_are_untouched(
    sessions: async_sessionmaker,
) -> None:
    student = await enrol_synthetic(sessions)
    await sync_testers(sessions, frozenset({X}))
    await sync_testers(sessions, frozenset())
    rows = await mappings(sessions)
    assert set(rows) == {X, student.telegram_user_id}
    assert rows[student.telegram_user_id].revoked_at is None
    async with sessions() as session:
        by_enrol_testers = await session.scalar(
            select(func.count())
            .select_from(ConsentRecord)
            .where(ConsentRecord.recorded_by == "enrol-testers")
        )
        student_consents = await session.scalars(
            select(ConsentRecord).where(ConsentRecord.learner_key == student.learner_key)
        )
        student_withdrawn = [c.withdrawn_at for c in student_consents]
    assert by_enrol_testers == 1
    assert student_withdrawn == [None]


async def test_a_listed_id_already_enrolled_as_a_student_is_refused(
    sessions: async_sessionmaker,
) -> None:
    await enrol_synthetic(sessions, telegram_user_id=X)
    with pytest.raises(ValueError, match="non-tester") as caught:
        await sync_testers(sessions, frozenset({X}))
    assert str(X) not in str(caught.value)
