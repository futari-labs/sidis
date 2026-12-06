import asyncio
import logging

import pytest
import redis.asyncio as aioredis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis import crashpoints
from sidis.crashpoints import ENV_VAR, TEST_MARKERS_ENV_VAR
from sidis.db.models import (
    ConversationTurn,
    EscalationItem,
    EscalationSeverity,
    EscalationSource,
    TurnRole,
    TurnStatus,
)
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.turns import TurnRunner
from sidis.gateway.workers import Workers
from sidis.guards.markers import DISTRESS_MARKER
from tests.conftest import REDIS_PREFIX
from tests.graph.conftest import Harness, harness  # noqa: F401

FAST = (0.01, 0.01, 0.01)
MAX_ATTEMPTS = 1 + len(FAST)


class Exited(Exception):
    pass


def entry(update_id: int, text: str) -> InboxEntry:
    return InboxEntry(update_id, text, "2026-01-01T00:00:00+00:00")


async def no_typing(_: str) -> None:
    return None


async def escalations(sessions: async_sessionmaker) -> list[EscalationItem]:
    async with sessions() as session:
        return list((await session.scalars(select(EscalationItem))).all())


async def turn_rows(sessions: async_sessionmaker) -> set[tuple[TurnRole, TurnStatus]]:
    async with sessions() as session:
        rows = (await session.scalars(select(ConversationTurn))).all()
    return {(row.role, row.turn_status) for row in rows}


async def wait_until_drained(inbox: Inbox, key: str) -> None:
    for _ in range(300):
        if await inbox.head(key) is None:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the inbox did not drain")


def runner_for(harness: Harness, inbox: Inbox) -> TurnRunner:  # noqa: F811
    return TurnRunner(harness.graph, inbox, harness.sessions, no_typing, MAX_ATTEMPTS)


async def exhaust_attempts(harness: Harness, inbox: Inbox, runner: TurnRunner, e: InboxEntry):  # noqa: F811
    """Fail the turn at `send` until its attempts are used up, leaving the checkpoint at `send`."""
    assert harness.learner is not None
    harness.failures.append(RuntimeError("502"))
    await inbox.receive(harness.learner.learner_key, e)
    for _ in range(MAX_ATTEMPTS):
        await inbox.begin_attempt(e.update_id)
        with pytest.raises(RuntimeError):
            await runner.run(harness.learner.learner_key, e)


async def test_a_distress_turn_whose_send_keeps_failing_still_commits_its_escalation(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    workers = Workers(inbox, runner.run, 1, FAST, abandon=runner.abandon)
    harness.failures.append(RuntimeError("502"))
    await inbox.receive(key, entry(1, f"{DISTRESS_MARKER} synthetic"))
    caplog.set_level(logging.INFO)
    workers.notify(key)
    await wait_until_drained(inbox, key)
    await workers.close()
    (item,) = await escalations(harness.sessions)
    assert item.source is EscalationSource.DISTRESS
    assert item.severity is EscalationSeverity.IMMEDIATE
    assert await turn_rows(harness.sessions) == {
        (TurnRole.LEARNER, TurnStatus.DELIVERED),
        (TurnRole.SYSTEM, TurnStatus.UNDELIVERED),
    }
    assert harness.delivered == []
    assert f"escalation committed for abandoned turn learner={key} update_id=1" in caplog.text
    harness.failures.clear()
    await inbox.receive(key, entry(2, "what is pressure?"))
    workers = Workers(inbox, runner.run, 1, FAST, abandon=runner.abandon)
    workers.notify(key)
    await wait_until_drained(inbox, key)
    await workers.close()
    assert len(await escalations(harness.sessions)) == 1
    assert len(harness.delivered) == 1


async def test_recovery_of_an_exhausted_distress_turn_commits_its_escalation(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    await exhaust_attempts(harness, inbox, runner, entry(1, f"{DISTRESS_MARKER} synthetic"))
    assert await escalations(harness.sessions) == []
    await runner.recover_all()
    assert len(await escalations(harness.sessions)) == 1
    assert await inbox.learners() == []
    assert (TurnRole.SYSTEM, TurnStatus.UNDELIVERED) in await turn_rows(harness.sessions)


async def test_an_abandoned_turn_without_an_escalation_writes_nothing(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    workers = Workers(inbox, runner.run, 1, FAST, abandon=runner.abandon)
    harness.failures.append(RuntimeError("502"))
    await inbox.receive(key, entry(1, "what is pressure?"))
    workers.notify(key)
    await wait_until_drained(inbox, key)
    await workers.close()
    assert await escalations(harness.sessions) == []
    assert await turn_rows(harness.sessions) == set()


async def test_a_turn_abandoned_before_its_checkpoint_holds_this_update_commits_nothing(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    await harness.run_turn(1, f"{DISTRESS_MARKER} synthetic")
    assert len(await escalations(harness.sessions)) == 1
    stale = entry(2, "what is pressure?")
    await inbox.receive(key, stale)
    await runner.abandon(key, stale)
    assert len(await escalations(harness.sessions)) == 1
    assert await inbox.learners() == []


@pytest.mark.parametrize(
    "crash_at",
    ["after_abandon_undelivered", "after_send", "after_commit_tx", "before_ack"],
)
async def test_a_crash_at_any_point_of_the_abandon_path_still_yields_one_escalation(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
    crash_at: str,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    e = entry(1, f"{DISTRESS_MARKER} synthetic")
    await exhaust_attempts(harness, inbox, runner, e)

    def fake_exit(code: int) -> None:
        raise Exited

    monkeypatch.setattr(crashpoints.os, "_exit", fake_exit)
    if crash_at == "before_ack":
        real_abandon = inbox.abandon
        calls: list[int] = []

        async def abandon_once_then_ack(learner_key: str, head: InboxEntry) -> None:
            calls.append(1)
            if len(calls) == 1:
                raise Exited
            await real_abandon(learner_key, head)

        monkeypatch.setattr(inbox, "abandon", abandon_once_then_ack)
    else:
        monkeypatch.setenv(ENV_VAR, crash_at)
    with pytest.raises(Exited):
        await runner.abandon(key, e)
    monkeypatch.delenv(ENV_VAR, raising=False)
    await runner.abandon(key, e)
    assert len(await escalations(harness.sessions)) == 1
    assert await inbox.learners() == []
    assert (TurnRole.SYSTEM, TurnStatus.UNDELIVERED) in await turn_rows(harness.sessions)
    async with harness.sessions() as session:
        turns = await session.scalar(select(func.count()).select_from(ConversationTurn))
    assert turns == 2


@pytest.mark.parametrize(("flag", "items"), [("1", 1), (None, 0)])
async def test_abandon_commits_a_distress_marker_escalation_only_with_the_flag(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
    flag: str | None,
    items: int,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    if flag is None:
        monkeypatch.delenv(TEST_MARKERS_ENV_VAR)
    e = entry(1, f"{DISTRESS_MARKER} synthetic")
    await inbox.receive(key, e)
    await runner.abandon(key, e)
    assert len(await escalations(harness.sessions)) == items
    assert await inbox.learners() == []
