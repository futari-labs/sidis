from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import Update
from sqlalchemy.ext.asyncio import async_sessionmaker
from tools.fake_telegram.server import FakeTelegram, private_message_update

from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS, enrol_synthetic, revoke_identity
from sidis.gateway.handlers import Gateway
from sidis.gateway.inbox import Inbox
from sidis.gateway.ratelimit import RateLimiter
from sidis.gateway.whitelist import Whitelist
from tests.conftest import REDIS_PREFIX

RATE_LIMIT = 10


@dataclass
class Rig:
    fake: FakeTelegram
    bot: Bot
    dispatcher: Dispatcher
    inbox: Inbox
    notified: list[str]

    async def feed(self, update_id: int, user_id: int, text: str = "hello") -> None:
        update = Update.model_validate(private_message_update(update_id, user_id, text))
        await self.dispatcher.feed_update(self.bot, update)


@pytest.fixture
async def rig(sessions: async_sessionmaker, redis_client: aioredis.Redis) -> AsyncIterator[Rig]:
    fake = FakeTelegram()
    await fake.start()
    bot = Bot("123456:TEST", session=AiohttpSession(api=TelegramAPIServer.from_base(fake.base_url)))
    inbox = Inbox(redis_client, REDIS_PREFIX)
    notified: list[str] = []
    limiter = RateLimiter(redis_client, REDIS_PREFIX, RATE_LIMIT)
    gateway = Gateway(bot, sessions, inbox, notified.append, "pepper", Whitelist(sessions, limiter))
    dispatcher = Dispatcher()
    dispatcher.include_router(gateway.router())
    yield Rig(fake, bot, dispatcher, inbox, notified)
    await bot.session.close()
    await fake.stop()


async def test_unknown_user_gets_no_outbound_call_and_no_inbox_entry(rig: Rig) -> None:
    await rig.feed(1, SYNTHETIC_TELEGRAM_IDS.stop - 1)
    assert rig.fake.calls == []
    assert await rig.inbox.learners() == []
    assert rig.notified == []


async def test_revoked_identity_gets_no_outbound_call(
    rig: Rig, sessions: async_sessionmaker
) -> None:
    enrolment = await enrol_synthetic(sessions)
    await revoke_identity(sessions, enrolment.telegram_user_id)
    await rig.feed(1, enrolment.telegram_user_id)
    assert rig.fake.calls == []
    assert await rig.inbox.learners() == []


async def test_known_user_is_recorded_and_gets_a_typing_indicator(
    rig: Rig, sessions: async_sessionmaker
) -> None:
    enrolment = await enrol_synthetic(sessions)
    await rig.feed(7, enrolment.telegram_user_id, "hello")
    await rig.fake.wait_until(lambda: rig.fake.calls_to("sendChatAction"), 5)
    assert [e.update_id for e in await rig.inbox.entries(enrolment.learner_key)] == [7]
    assert rig.notified == [enrolment.learner_key]
    assert rig.fake.calls_to("sendChatAction")[0].chat_id == enrolment.telegram_user_id


async def test_redelivered_update_is_dropped(rig: Rig, sessions: async_sessionmaker) -> None:
    enrolment = await enrol_synthetic(sessions)
    await rig.feed(7, enrolment.telegram_user_id)
    await rig.feed(7, enrolment.telegram_user_id)
    assert len(await rig.inbox.entries(enrolment.learner_key)) == 1
    assert rig.notified == [enrolment.learner_key]


async def test_log_id_is_a_keyed_hash() -> None:
    from sidis.gateway.identity import log_id

    assert log_id("p1", 5) != log_id("p2", 5)
    assert "5" != log_id("p1", 5)
    assert len(log_id("p1", 5)) == 64


async def test_ignored_sender_is_logged_only_as_a_hash(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    stranger = SYNTHETIC_TELEGRAM_IDS.stop - 2
    await rig.feed(1, stranger)
    assert "ignored unknown or revoked sender=" in caplog.text
    assert str(stranger) not in caplog.text
