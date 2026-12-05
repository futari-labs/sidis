import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import Update
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker
from tools.fake_telegram.server import FakeTelegram, private_message_update

from sidis.admin.bot import AdminBot, make_admin_bot
from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS, enrol_synthetic
from sidis.admin.views import make_readonly_engine, make_readonly_sessions
from sidis.config import Settings
from sidis.db.models import EscalationItem
from sidis.db.models.enums import EscalationSeverity, EscalationSource, EscalationStatus

ADMIN_ID = SYNTHETIC_TELEGRAM_IDS.start + 901
OTHER_ID = SYNTHETIC_TELEGRAM_IDS.start + 902


@dataclass
class Rig:
    fake: FakeTelegram
    bot: Bot
    dispatcher: Dispatcher

    async def feed(self, user_id: int, text: str, update_id: int = 1) -> None:
        update = Update.model_validate(private_message_update(update_id, user_id, text))
        await self.dispatcher.feed_update(self.bot, update)


@pytest.fixture
async def rig(database_url: str, sessions: async_sessionmaker) -> AsyncIterator[Rig]:
    fake = FakeTelegram()
    await fake.start()
    bot = Bot(
        "654321:ADMIN", session=AiohttpSession(api=TelegramAPIServer.from_base(fake.base_url))
    )
    engine = make_readonly_engine(database_url)
    admin = AdminBot(bot, make_readonly_sessions(engine), frozenset({ADMIN_ID}), "pepper")
    dispatcher = Dispatcher()
    dispatcher.include_router(admin.router())
    yield Rig(fake, bot, dispatcher)
    await bot.session.close()
    await engine.dispose()
    await fake.stop()


async def seed_escalations(sessions: async_sessionmaker) -> str:
    enrolment = await enrol_synthetic(sessions)
    async with sessions.begin() as session:
        for severity in (EscalationSeverity.IMMEDIATE, EscalationSeverity.DIGEST):
            session.add(
                EscalationItem(
                    escalation_id=uuid.uuid4(),
                    learner_key=enrolment.learner_key,
                    source=EscalationSource.DISTRESS,
                    severity=severity,
                    status=EscalationStatus.OPEN,
                )
            )
    return enrolment.learner_key


async def test_non_admin_gets_no_outbound_call(rig: Rig) -> None:
    await rig.feed(OTHER_ID, "/status")
    await rig.feed(OTHER_ID, "/escalations", update_id=2)
    assert rig.fake.calls == []


async def test_admin_status_reports_the_open_count(rig: Rig, sessions: async_sessionmaker) -> None:
    await seed_escalations(sessions)
    await rig.feed(ADMIN_ID, "/status")
    (sent,) = rig.fake.sent_to(ADMIN_ID)
    assert "open escalations: 2" in sent.params["text"]
    assert "turns in the last 24h: 0" in sent.params["text"]
    assert "uptime:" in sent.params["text"]


async def test_admin_escalations_list_key_severity_and_age_only(
    rig: Rig, sessions: async_sessionmaker
) -> None:
    learner_key = await seed_escalations(sessions)
    await rig.feed(ADMIN_ID, "/escalations")
    (sent,) = rig.fake.sent_to(ADMIN_ID)
    lines = sent.params["text"].splitlines()
    assert lines[0] == "open escalations: 2"
    assert lines[1:] == [f"{learner_key} IMMEDIATE 0m", f"{learner_key} DIGEST 0m"]


async def test_admin_text_that_is_not_a_command_gets_no_reply(rig: Rig) -> None:
    await rig.feed(ADMIN_ID, "hello")
    assert rig.fake.calls == []


async def test_admin_session_refuses_a_write(
    database_url: str, sessions: async_sessionmaker
) -> None:
    learner_key = await seed_escalations(sessions)
    engine = make_readonly_engine(database_url)
    try:
        readonly = make_readonly_sessions(engine)
        async with readonly() as session:
            with pytest.raises(DBAPIError, match="read-only"):
                await session.execute(
                    text("UPDATE escalation_item SET status = 'RESOLVED' WHERE learner_key = :k"),
                    {"k": learner_key},
                )
    finally:
        await engine.dispose()
    async with sessions() as session:
        remaining = await session.scalar(
            text("SELECT count(*) FROM escalation_item WHERE status = 'OPEN'")
        )
    assert remaining == 2


def settings(monkeypatch: pytest.MonkeyPatch, token: str | None, ids: str) -> Settings:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", ids)
    if token is None:
        monkeypatch.delenv("ADMIN_TELEGRAM_BOT_TOKEN", raising=False)
    else:
        monkeypatch.setenv("ADMIN_TELEGRAM_BOT_TOKEN", token)
    return Settings(_env_file=None)


@pytest.mark.parametrize("token", [None, ""])
def test_unset_admin_token_starts_no_admin_bot(
    monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    assert make_admin_bot(settings(monkeypatch, token, str(ADMIN_ID))) is None


def test_admin_token_without_admin_ids_starts_no_admin_bot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert make_admin_bot(settings(monkeypatch, "654321:ADMIN", "")) is None


async def test_admin_token_with_ids_builds_the_bot(monkeypatch: pytest.MonkeyPatch) -> None:
    admin = make_admin_bot(settings(monkeypatch, "654321:ADMIN", str(ADMIN_ID)))
    assert admin is not None
    await admin.close()


def test_admin_token_is_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    config = settings(monkeypatch, "654321:ADMIN", str(ADMIN_ID))
    assert "654321:ADMIN" not in repr(config)


async def test_a_polling_failure_is_contained(
    rig: Rig, sessions: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("polling broke")

    monkeypatch.setattr(Dispatcher, "start_polling", broken)
    admin = AdminBot(rig.bot, sessions, frozenset({ADMIN_ID}), "pepper")
    await admin.run(polling_timeout=1)
