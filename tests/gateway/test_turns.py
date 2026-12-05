import asyncio
import logging
from datetime import UTC, datetime

import pytest
import redis.asyncio as aioredis

from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.turns import TurnRunner
from sidis.gateway.workers import Workers
from tests.conftest import REDIS_PREFIX
from tests.gateway.test_consent import withdraw
from tests.graph.conftest import Harness, harness  # noqa: F401


def entry(update_id: int) -> InboxEntry:
    return InboxEntry(update_id, "hello", "2026-01-01T00:00:00+00:00")


async def thread_values(harness: Harness, key: str) -> dict:  # noqa: F811
    snapshot = await harness.graph.aget_state({"configurable": {"thread_id": key}})
    return dict(snapshot.values)


async def test_worker_acks_queued_entries_without_a_turn_after_withdrawal(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    workers = Workers(inbox, runner.run, 1)
    for update_id in (1, 2, 3):
        await inbox.receive(key, entry(update_id))
    await withdraw(harness.sessions, key, datetime.now(UTC))
    caplog.set_level(logging.INFO)
    workers.notify(key)
    for _ in range(100):
        if await inbox.head(key) is None:
            break
        await asyncio.sleep(0.05)
    await workers.close()
    assert await inbox.head(key) is None
    assert harness.delivered == []
    assert caplog.text.count(f"refused no_consent learner={key} update_id=") == 3
    assert await thread_values(harness, key) == {}


async def test_startup_recovery_acks_without_a_turn_after_withdrawal(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(key, entry(1))
    await withdraw(harness.sessions, key, datetime.now(UTC))
    await runner.recover_all()
    assert await inbox.learners() == []
    assert harness.delivered == []
    assert await thread_values(harness, key) == {}


async def test_active_consent_still_runs_the_turn(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(key, entry(1))
    await runner.recover_all()
    assert await inbox.learners() == []
    assert len(harness.delivered) == 1


async def _no_typing(_: str) -> None:
    return None
