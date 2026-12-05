"""Invariant 5: a Telegram ID lives only in `identity.identity_map`."""

import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import psycopg
import pytest
import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import Update
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker
from tools.fake_telegram.server import FakeTelegram, private_message_update
from tools.live.blobs import checkpoint_blob_leaks

from sidis.admin.enrol import Enrolment, enrol_synthetic
from sidis.db.session import Role
from sidis.gateway.handlers import Gateway, make_deliver
from sidis.gateway.inbox import Inbox
from sidis.gateway.turns import TurnRunner
from sidis.gateway.whitelist import Whitelist
from tests.conftest import REDIS_PREFIX, TEST_DB
from tests.graph.conftest import split_role_graph

IDENTITY_TABLE = "identity.identity_map"


async def can_select_identity(sessions: async_sessionmaker) -> bool:
    try:
        async with sessions() as session:
            await session.execute(text(f"SELECT telegram_user_id FROM {IDENTITY_TABLE}"))
    except DBAPIError as error:
        assert getattr(error.orig, "sqlstate", None) == "42501"
        return False
    return True


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (Role.TUTOR, False),
        (Role.COMMIT, False),
        (Role.CHECKPOINT, False),
        (Role.EXAMINER, False),
        (Role.ADMIN, False),
        (Role.GATEWAY, True),
        (Role.ENROL, True),
    ],
)
async def test_only_the_gateway_and_enrol_roles_can_read_identity(
    role_sessions: Callable[[Role], async_sessionmaker], role: Role, allowed: bool
) -> None:
    assert await can_select_identity(role_sessions(role)) is allowed


def table_dump(include_identity: bool) -> str:
    """Every row of every table as text, the checkpoint tables included."""
    schemas = (
        "('public', 'raw', 'langgraph')"
        if not include_identity
        else ("('public', 'raw', 'langgraph', 'identity')")
    )
    parts: list[str] = []
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        tables = conn.execute(
            f"SELECT schemaname, tablename FROM pg_tables WHERE schemaname IN {schemas}"
        ).fetchall()
        for schema, table in tables:
            parts.extend(
                row[0]
                for row in conn.execute(f'SELECT t::text FROM {schema}."{table}" t')  # type: ignore[arg-type]
            )
    return "\n".join(parts)


async def redis_dump(client: aioredis.Redis) -> str:
    parts: list[str] = []
    async for key in client.scan_iter(f"{REDIS_PREFIX}*"):
        parts.append(key)
        kind = await client.type(key)
        if kind == "string":
            parts.append(str(await client.get(key)))
        elif kind == "list":
            parts.extend(map(str, await client.lrange(key, 0, -1)))
        elif kind == "set":
            parts.extend(map(str, await client.smembers(key)))
        elif kind == "hash":
            parts.extend(map(str, (await client.hgetall(key)).items()))
    return "\n".join(parts)


@dataclass
class Turn:
    learner: Enrolment
    logs: str
    redis_while_queued: str
    redis_after: str
    sent_to_telegram: int


async def _no_typing(_: str) -> None:
    return None


@pytest.fixture
async def one_turn(
    database_url: str,
    sessions: async_sessionmaker,
    role_sessions: Callable[[Role], async_sessionmaker],
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
) -> AsyncIterator[Turn]:
    from sidis.db.seed import seed_synthetic_chunk

    await seed_synthetic_chunk(sessions)
    learner = await enrol_synthetic(sessions)
    fake = FakeTelegram()
    await fake.start()
    bot = Bot("123456:TEST", session=AiohttpSession(api=TelegramAPIServer.from_base(fake.base_url)))
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    notified: list[str] = []
    gateway_sessions = role_sessions(Role.GATEWAY)
    gateway = Gateway(
        bot, gateway_sessions, inbox, notified.append, "pepper", Whitelist(gateway_sessions)
    )
    dispatcher = Dispatcher()
    dispatcher.include_router(gateway.router())
    caplog.set_level(logging.DEBUG)
    try:
        async with split_role_graph(
            database_url, role_sessions, make_deliver(bot, gateway_sessions)
        ) as graph:
            update = Update.model_validate(
                private_message_update(1, learner.telegram_user_id, "hi")
            )
            await dispatcher.feed_update(bot, update)
            queued = await redis_dump(redis_client)
            entry = await inbox.head(learner.learner_key)
            assert entry is not None
            await TurnRunner(graph, inbox, gateway_sessions, _no_typing, 4).run(
                learner.learner_key, entry
            )
        yield Turn(
            learner=learner,
            logs=caplog.text,
            redis_while_queued=queued,
            redis_after=await redis_dump(redis_client),
            sent_to_telegram=len(fake.sent_messages()),
        )
    finally:
        await bot.session.close()
        await fake.stop()


async def test_a_full_turn_leaves_no_telegram_id_outside_the_identity_schema(
    one_turn: Turn,
) -> None:
    tg_id = str(one_turn.learner.telegram_user_id)
    assert one_turn.sent_to_telegram == 1
    assert "received update_id=1" in one_turn.logs
    assert "hi" in one_turn.redis_while_queued
    assert tg_id not in one_turn.logs
    assert tg_id not in one_turn.redis_while_queued
    assert tg_id not in one_turn.redis_after
    assert tg_id not in table_dump(include_identity=False)
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        leaks = checkpoint_blob_leaks(
            lambda sql: conn.execute(sql).fetchall(),  # type: ignore[arg-type]
            [one_turn.learner.telegram_user_id],
        )
    assert leaks == []


async def test_the_dump_finds_the_id_when_the_identity_schema_is_included(one_turn: Turn) -> None:
    assert str(one_turn.learner.telegram_user_id) in table_dump(include_identity=True)
