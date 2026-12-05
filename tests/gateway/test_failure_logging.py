import logging
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import enrol_synthetic
from sidis.gateway import handlers
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.workers import Workers
from tests.conftest import REDIS_PREFIX, TEST_DB
from tests.gateway.test_gateway import Rig, rig  # noqa: F401
from tests.graph.conftest import Harness, harness  # noqa: F401

SECRET_TEXT = "my-secret-question-about-pressure"


@contextmanager
def table_renamed(schema: str, table: str) -> Iterator[None]:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        conn.execute(f'ALTER TABLE "{schema}"."{table}" RENAME TO "{table}_gone"')
        try:
            yield
        finally:
            conn.execute(f'ALTER TABLE "{schema}"."{table}_gone" RENAME TO "{table}"')


async def test_receipt_database_error_logs_no_telegram_id_or_text_and_exits(
    rig: Rig,  # noqa: F811
    sessions: async_sessionmaker,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enrolment = await enrol_synthetic(sessions)
    exits: list[int] = []

    def fake_exit(code: int) -> None:
        exits.append(code)
        raise SystemExit(code)

    monkeypatch.setattr(handlers.os, "_exit", fake_exit)
    caplog.set_level(logging.DEBUG)
    with table_renamed("identity", "identity_map"), pytest.raises(SystemExit):
        await rig.feed(7, enrolment.telegram_user_id, SECRET_TEXT)
    assert exits == [handlers.RECEIPT_FAILURE_EXIT]
    assert "receipt failed" in caplog.text
    assert str(enrolment.telegram_user_id) not in caplog.text
    assert SECRET_TEXT not in caplog.text
    assert await rig.inbox.learners() == []


async def test_commit_database_error_logs_no_telegram_id_or_text(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key

    async def run_turn(key: str, entry: InboxEntry) -> None:
        await harness.run_turn(entry.update_id, entry.text)

    workers = Workers(inbox, run_turn, 1)
    await inbox.receive(learner_key, InboxEntry(1, SECRET_TEXT, "2026-01-01T00:00:00+00:00"))
    caplog.set_level(logging.DEBUG)
    try:
        with table_renamed("raw", "turn_text"):
            workers.notify(learner_key)
            for _ in range(100):
                if "turn failed" in caplog.text:
                    break
                await __import__("asyncio").sleep(0.05)
    finally:
        await workers.close()
    assert "turn failed" in caplog.text
    assert str(harness.learner.telegram_user_id) not in caplog.text
    assert SECRET_TEXT not in caplog.text
