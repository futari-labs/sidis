from collections.abc import AsyncIterator

import pytest
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.methods import GetUpdates
from tools.fake_telegram.server import FakeTelegram

USER = 10_000_000_000_001


@pytest.fixture
async def fake() -> AsyncIterator[FakeTelegram]:
    server = FakeTelegram()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
async def bot(fake: FakeTelegram) -> AsyncIterator[Bot]:
    session = AiohttpSession(api=TelegramAPIServer.from_base(fake.base_url))
    b = Bot("123456:TEST", session=session)
    yield b
    await b.session.close()


async def test_aiogram_accepts_getme_and_sendmessage(fake: FakeTelegram, bot: Bot) -> None:
    me = await bot.me()
    assert me.is_bot
    sent = await bot.send_message(USER, "hello")
    assert sent.text == "hello"
    assert [c.method for c in fake.calls] == ["getMe", "sendMessage"]


async def test_updates_stay_until_an_offset_confirms_them(fake: FakeTelegram, bot: Bot) -> None:
    for update_id in (1, 2, 3):
        fake.inject(USER, f"m{update_id}", update_id)
    first = await bot(GetUpdates(timeout=0))
    assert [u.update_id for u in first] == [1, 2, 3]
    again = await bot(GetUpdates(timeout=0))
    assert [u.update_id for u in again] == [1, 2, 3]
    after_confirm = await bot(GetUpdates(offset=3, timeout=0))
    assert [u.update_id for u in after_confirm] == [3]
    assert fake.calls[-1].offset == 3
    assert (await bot(GetUpdates(offset=4, timeout=0))) == []


async def test_long_poll_wakes_on_inject(fake: FakeTelegram, bot: Bot) -> None:
    import asyncio

    poll = asyncio.create_task(bot(GetUpdates(timeout=5)))
    await asyncio.sleep(0.1)
    fake.inject(USER, "late")
    updates = await asyncio.wait_for(poll, 2)
    assert [u.message.text for u in updates] == ["late"]
    assert fake.calls[-1].update_ids == [updates[0].update_id]
    assert updates[0].update_id in fake.handed_at
