from collections.abc import AsyncIterator

import pytest
import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import Update
from sqlalchemy.ext.asyncio import async_sessionmaker
from tools.fake_telegram.server import FakeTelegram, private_message_update

from sidis.admin.enrol import enrol_synthetic, sync_testers
from sidis.gateway.handlers import Gateway, make_deliver
from sidis.gateway.identity import active_learner_key
from sidis.gateway.inbox import Inbox
from sidis.gateway.whitelist import Whitelist
from tests.conftest import REDIS_PREFIX
from tests.tester.ids import X, Y


class Rig:
    def __init__(
        self, fake: FakeTelegram, bot: Bot, inbox: Inbox, sessions: async_sessionmaker
    ) -> None:
        self.fake, self.bot, self.inbox, self.sessions = fake, bot, inbox, sessions
        self.notified: list[str] = []

    async def feed(self, listed: frozenset[int], user_id: int) -> None:
        gateway = Gateway(
            self.bot,
            self.sessions,
            self.inbox,
            self.notified.append,
            "pepper",
            Whitelist(self.sessions, listed),
        )
        dispatcher = Dispatcher()
        dispatcher.include_router(gateway.router())
        update = Update.model_validate(private_message_update(1, user_id, "hello"))
        await dispatcher.feed_update(self.bot, update)


@pytest.fixture
async def rig(sessions: async_sessionmaker, redis_client: aioredis.Redis) -> AsyncIterator[Rig]:
    fake = FakeTelegram()
    await fake.start()
    bot = Bot("123456:TEST", session=AiohttpSession(api=TelegramAPIServer.from_base(fake.base_url)))
    yield Rig(fake, bot, Inbox(redis_client, REDIS_PREFIX, 10), sessions)
    await bot.session.close()
    await fake.stop()


async def test_a_listed_tester_is_served(rig: Rig, sessions: async_sessionmaker) -> None:
    await sync_testers(sessions, frozenset({X}))
    await rig.feed(frozenset({X}), X)
    assert len(await rig.inbox.learners()) == 1
    assert rig.notified[0].startswith("tst_")


async def test_an_active_tester_mapping_is_refused_when_the_id_is_not_listed(
    rig: Rig, sessions: async_sessionmaker
) -> None:
    await sync_testers(sessions, frozenset({X, Y}))
    await rig.feed(frozenset({X}), Y)
    assert rig.fake.calls == []
    assert await rig.inbox.learners() == []
    assert rig.notified == []


async def test_an_empty_list_refuses_every_tester(rig: Rig, sessions: async_sessionmaker) -> None:
    await sync_testers(sessions, frozenset({X}))
    await rig.feed(frozenset(), X)
    assert await rig.inbox.learners() == []


async def test_students_do_not_depend_on_the_admin_list(
    rig: Rig, sessions: async_sessionmaker
) -> None:
    student = await enrol_synthetic(sessions)
    await rig.feed(frozenset(), student.telegram_user_id)
    assert rig.notified == [student.learner_key]


async def test_a_reply_to_an_unlisted_tester_is_not_sent(
    rig: Rig, sessions: async_sessionmaker
) -> None:
    await sync_testers(sessions, frozenset({X}))
    key = await active_learner_key(sessions, X)
    assert key is not None
    assert await make_deliver(rig.bot, sessions, frozenset())(key, "reply") is False
    assert rig.fake.sent_messages() == []
    assert await make_deliver(rig.bot, sessions, frozenset({X}))(key, "reply") is True
    assert len(rig.fake.sent_messages()) == 1
