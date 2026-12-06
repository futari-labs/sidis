import asyncio
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import Update
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker
from tools.fake_telegram.server import FakeTelegram, private_message_update

from sidis.admin import bot as admin_module
from sidis.admin.bot import AdminBot, make_admin_bot
from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS, enrol_synthetic
from sidis.admin.views import status_text
from sidis.config import Settings
from sidis.db.engine import make_sessions
from sidis.db.models import (
    ConversationTurn,
    EscalationItem,
    Session,
    TurnCategory,
    TurnRole,
    TurnStatus,
)
from sidis.db.models.enums import (
    EscalationSeverity,
    EscalationSource,
    EscalationStatus,
)
from sidis.db.session import Role, WrongRoleError, admin_engine, role_url
from sidis.gateway import app as app_module
from tests.conftest import REDIS_PREFIX

ADMIN_ID = SYNTHETIC_TELEGRAM_IDS.start + 901
OTHER_ID = SYNTHETIC_TELEGRAM_IDS.start + 902


@dataclass
class Rig:
    fake: FakeTelegram
    bot: Bot
    admin: AdminBot

    async def feed(
        self, user_id: int, text: str, update_id: int = 1, chat_type: str = "private"
    ) -> None:
        raw = private_message_update(update_id, user_id, text)
        if chat_type != "private":
            raw["message"]["chat"] = {"id": -user_id, "type": chat_type, "title": "group"}
        update = Update.model_validate(raw)
        await self.admin.dispatcher.feed_update(self.bot, update)


@pytest.fixture
async def rig(database_url: str, sessions: async_sessionmaker) -> AsyncIterator[Rig]:
    fake = FakeTelegram()
    await fake.start()
    bot = Bot(
        "654321:ADMIN", session=AiohttpSession(api=TelegramAPIServer.from_base(fake.base_url))
    )
    engine = admin_engine(role_url(database_url, Role.ADMIN))
    admin = AdminBot(bot, make_sessions(engine), frozenset({ADMIN_ID}), "pepper")
    yield Rig(fake, bot, admin)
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


async def seed_turns(sessions: async_sessionmaker, ages: list[timedelta]) -> None:
    enrolment = await enrol_synthetic(sessions)
    session_id = uuid.uuid4()
    now = datetime.now().astimezone()
    async with sessions.begin() as session:
        session.add(Session(session_id=session_id, learner_key=enrolment.learner_key))
        await session.flush()
        for age in ages:
            session.add(
                ConversationTurn(
                    turn_id=uuid.uuid4(),
                    session_id=session_id,
                    role=TurnRole.TEACHER,
                    turn_status=TurnStatus.DELIVERED,
                    turn_category=TurnCategory.INSTRUCTIONAL_GUIDANCE,
                    content_ref="ref",
                    created_at=now - age,
                )
            )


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


@pytest.mark.parametrize("chat_type", ["group", "supergroup", "channel"])
async def test_admin_in_a_non_private_chat_gets_no_outbound_call(
    rig: Rig, sessions: async_sessionmaker, chat_type: str, caplog: pytest.LogCaptureFixture
) -> None:
    await seed_escalations(sessions)
    caplog.set_level(logging.INFO, logger="sidis.admin.bot")
    await rig.feed(ADMIN_ID, "/escalations", chat_type=chat_type)
    await rig.feed(ADMIN_ID, "/status", update_id=2, chat_type=chat_type)
    assert rig.fake.calls == []
    assert f"chat={chat_type}" in caplog.text
    assert str(ADMIN_ID) not in caplog.text


async def test_admin_status_counts_only_turns_in_the_last_24_hours(
    rig: Rig, sessions: async_sessionmaker
) -> None:
    await seed_turns(
        sessions,
        [timedelta(hours=1), timedelta(hours=23), timedelta(hours=25), timedelta(days=3)],
    )
    rig.admin.started = time.monotonic() - 3 * 3600
    await rig.feed(ADMIN_ID, "/status")
    (sent,) = rig.fake.sent_to(ADMIN_ID)
    fields = dict(line.split(": ") for line in sent.params["text"].splitlines())
    assert fields["turns in the last 24h"] == "2"
    assert re.fullmatch(r"3h", fields["uptime"])


@pytest.mark.parametrize(
    ("uptime", "expected"),
    [
        (timedelta(seconds=59), "0m"),
        (timedelta(minutes=5), "5m"),
        (timedelta(hours=26), "1d"),
    ],
)
async def test_status_uptime_is_formatted_by_age(
    sessions: async_sessionmaker, uptime: timedelta, expected: str
) -> None:
    text = await status_text(sessions, uptime)
    assert text.splitlines()[0] == f"uptime: {expected}"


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


def settings(
    monkeypatch: pytest.MonkeyPatch,
    token: str | None,
    ids: str,
    student_token: str = "123456:TEST",
    database_url: str | None = None,
) -> Settings:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", student_token)
    if database_url is not None:
        monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", ids)
    if token is None:
        monkeypatch.delenv("ADMIN_TELEGRAM_BOT_TOKEN", raising=False)
    else:
        monkeypatch.setenv("ADMIN_TELEGRAM_BOT_TOKEN", token)
    return Settings(_env_file=None)


@pytest.mark.parametrize("token", [None, ""])
async def test_unset_admin_token_starts_no_admin_bot(
    monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    assert await make_admin_bot(settings(monkeypatch, token, str(ADMIN_ID))) is None


async def test_admin_token_without_admin_ids_starts_no_admin_bot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await make_admin_bot(settings(monkeypatch, "654321:ADMIN", "")) is None


async def test_admin_token_with_ids_builds_the_bot_on_the_admin_role(
    monkeypatch: pytest.MonkeyPatch, database_url: str
) -> None:
    admin = await make_admin_bot(
        settings(monkeypatch, "654321:ADMIN", str(ADMIN_ID), database_url=database_url)
    )
    assert admin is not None
    try:
        async with admin.sessions() as session:
            row = (await session.execute(text("SELECT current_user, session_user"))).one()
        assert tuple(row) == (Role.ADMIN.value, Role.ADMIN.value)
    finally:
        await admin.close()


async def test_the_admin_bot_refuses_to_start_on_the_owner_url(
    monkeypatch: pytest.MonkeyPatch, database_url: str
) -> None:
    config = settings(monkeypatch, "654321:ADMIN", str(ADMIN_ID), database_url=database_url)
    config.admin_database_url = database_url
    with pytest.raises(WrongRoleError):
        await make_admin_bot(config)


async def test_the_production_admin_bot_refuses_a_write(
    monkeypatch: pytest.MonkeyPatch, database_url: str, sessions: async_sessionmaker
) -> None:
    learner_key = await seed_escalations(sessions)
    admin = await make_admin_bot(
        settings(monkeypatch, "654321:ADMIN", str(ADMIN_ID), database_url=database_url)
    )
    assert admin is not None
    try:
        async with admin.sessions() as session:
            with pytest.raises(DBAPIError, match="read-only"):
                await session.execute(
                    text("UPDATE escalation_item SET status = 'RESOLVED' WHERE learner_key = :k"),
                    {"k": learner_key},
                )
    finally:
        await admin.close()
    async with sessions() as session:
        remaining = await session.scalar(
            text("SELECT count(*) FROM escalation_item WHERE status = 'OPEN'")
        )
    assert remaining == 2


@pytest.mark.parametrize("token", ["no-colon-SECRETzq9", "654321:ADMIN SECRETzq9", "abc:"])
async def test_a_malformed_admin_token_starts_no_admin_bot(
    monkeypatch: pytest.MonkeyPatch, token: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    assert await make_admin_bot(settings(monkeypatch, token, str(ADMIN_ID))) is None
    assert "TokenValidationError" in caplog.text
    assert "SECRETzq9" not in caplog.text
    assert token not in caplog.text


async def test_an_admin_token_equal_to_the_student_token_starts_no_admin_bot(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    config = settings(monkeypatch, "777777:SHAREDsecret", str(ADMIN_ID), "777777:SHAREDsecret")
    assert await make_admin_bot(config) is None
    assert "SHAREDsecret" not in caplog.text
    assert "777777" not in caplog.text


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


async def test_getme_failure_is_retried_until_it_succeeds(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(admin_module, "IDENTITY_RETRY_START", 0.01)
    attempts = 0

    async def flaky() -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ConnectionError("SECRETzq9")

    async def polling(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(rig.bot, "me", flaky)
    monkeypatch.setattr(Dispatcher, "start_polling", polling)
    await rig.admin.run(polling_timeout=1)
    assert attempts == 3
    assert caplog.text.count("getMe failed: ConnectionError") == 2
    assert "SECRETzq9" not in caplog.text


async def test_shutdown_stops_polling_and_survives_a_failing_close(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.admin.start(polling_timeout=1)
    await rig.fake.wait_until(lambda: rig.fake.calls_to("getUpdates"), 5)

    async def broken() -> None:
        raise RuntimeError("close failed")

    monkeypatch.setattr(rig.admin, "close", broken)
    await asyncio.wait_for(rig.admin.shutdown(), 5)
    assert rig.admin.task is not None and rig.admin.task.done()


def app_settings(
    monkeypatch: pytest.MonkeyPatch, database_url: str, fake: FakeTelegram
) -> Settings:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    return Settings(
        _env_file=None,
        database_url=database_url,
        redis_prefix=REDIS_PREFIX,
        telegram_api_base=fake.base_url,
        polling_timeout=1,
        admin_telegram_bot_token="654321:ADMIN",
        admin_telegram_ids=frozenset({ADMIN_ID}),
    )


async def test_run_starts_the_admin_bot_and_still_closes_workers_when_its_shutdown_fails(
    monkeypatch: pytest.MonkeyPatch, database_url: str, sessions: async_sessionmaker
) -> None:
    monkeypatch.delenv("SIDIS_TEST_MARKERS")
    await seed_escalations(sessions)
    fake = FakeTelegram()
    await fake.start()
    admin_fake = fake.enable_admin("654321:ADMIN")
    closed: list[bool] = []
    real_close = app_module.Workers.close

    async def spy_close(self: app_module.Workers) -> None:
        closed.append(True)
        await real_close(self)

    async def broken(self: AdminBot) -> None:
        raise RuntimeError("close failed")

    monkeypatch.setattr(app_module.Workers, "close", spy_close)
    monkeypatch.setattr(AdminBot, "close", broken)
    run = asyncio.create_task(app_module.run(app_settings(monkeypatch, database_url, fake)))
    try:
        assert await admin_fake.wait_until(lambda: admin_fake.calls_to("getUpdates"), 15)
        admin_fake.inject(ADMIN_ID, "/status")
        assert await admin_fake.wait_until(lambda: admin_fake.sent_to(ADMIN_ID), 10)
        assert "open escalations: 2" in admin_fake.sent_to(ADMIN_ID)[0].params["text"]
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        await fake.stop()
    assert closed == [True]
