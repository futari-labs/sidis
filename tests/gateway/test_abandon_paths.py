"""Every route into `TurnRunner.abandon`: a distress message ends with one IMMEDIATE escalation, any
other message with none, wherever its turn failed."""

import asyncio
import logging
import time

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db import keys
from sidis.db.models import (
    ConversationTurn,
    EscalationSeverity,
    EscalationSource,
    TurnRole,
    TurnStatus,
    TurnText,
)
from sidis.gateway import workers as workers_module
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.turns import TurnRunner
from sidis.gateway.workers import Workers
from sidis.graph.state import turn_input
from sidis.guards.markers import DISTRESS_MARKER
from sidis.prompts import load_fixed_reply
from tests.conftest import REDIS_PREFIX
from tests.gateway.test_abandon import (
    FAST,
    entry,
    escalations,
    runner_for,
    turn_rows,
    wait_until_drained,
)
from tests.graph.conftest import Harness, harness  # noqa: F401

FAULT_ENV = "SIDIS_FAIL_TURN_AT"
SAFE_REPLY = load_fixed_reply("safe_reply").text
DISTRESS = f"{DISTRESS_MARKER} synthetic"


async def drain(inbox: Inbox, runner: TurnRunner, key: str) -> None:
    workers = Workers(inbox, runner.run, 1, FAST, abandon=runner.abandon)
    workers.notify(key)
    await wait_until_drained(inbox, key)
    await workers.close()


async def bodies(sessions: async_sessionmaker) -> dict[tuple[TurnRole, TurnStatus], str]:
    async with sessions() as session:
        rows = (
            await session.execute(
                select(ConversationTurn.role, ConversationTurn.turn_status, TurnText.body).join(
                    TurnText, TurnText.turn_id == ConversationTurn.turn_id
                )
            )
        ).all()
    return {(role, status): body for role, status, body in rows}


@pytest.mark.parametrize("node", ["input_guard", "load_state", "teacher", "output_guard", "send"])
async def test_an_ordinary_turn_after_a_distress_turn_never_inherits_its_escalation(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
    node: str,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    await harness.run_turn(1, DISTRESS)
    before = await bodies(harness.sessions)
    monkeypatch.setenv(FAULT_ENV, f"2:9:{node}")
    await inbox.receive(key, entry(2, "what is pressure?"))
    await drain(inbox, runner, key)
    (item,) = await escalations(harness.sessions)
    assert item.source is EscalationSource.DISTRESS
    assert await bodies(harness.sessions) == before
    assert await inbox.learners() == []


@pytest.mark.parametrize(
    "node", ["input_guard", "alert_human", "safe_reply", "output_guard", "send", "commit"]
)
async def test_a_distress_turn_that_fails_at_any_node_yields_exactly_one_escalation(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
    node: str,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    monkeypatch.setenv(FAULT_ENV, f"1:9:{node}")
    await inbox.receive(key, entry(1, DISTRESS))
    await drain(inbox, runner, key)
    (item,) = await escalations(harness.sessions)
    assert item.severity is EscalationSeverity.IMMEDIATE
    status = TurnStatus.DELIVERED if node == "commit" else TurnStatus.UNDELIVERED
    assert await bodies(harness.sessions) == {
        (TurnRole.LEARNER, TurnStatus.DELIVERED): DISTRESS,
        (TurnRole.SYSTEM, status): SAFE_REPLY,
    }
    assert len(harness.delivered) == (1 if node == "commit" else 0)


async def test_a_distress_turn_abandoned_with_no_checkpoint_at_all_is_committed(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    e = entry(1, DISTRESS)
    await inbox.receive(key, e)
    await runner.abandon(key, e)
    assert len(await escalations(harness.sessions)) == 1
    assert harness.delivered == []
    assert await inbox.learners() == []


async def test_abandoning_a_turn_that_already_committed_touches_nothing(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    config = {"configurable": {"thread_id": key}}
    await harness.run_turn(1, DISTRESS)
    before = [s.config async for s in harness.graph.aget_state_history(config)]
    e = entry(1, DISTRESS)
    await inbox.receive(key, e)
    await runner.abandon(key, e)
    assert [s.config async for s in harness.graph.aget_state_history(config)] == before
    assert len(await escalations(harness.sessions)) == 1
    assert await inbox.learners() == []


async def test_a_new_turns_checkpoint_holds_nothing_of_the_previous_turn(
    harness: Harness,  # noqa: F811
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    config = {"configurable": {"thread_id": key}}
    await harness.run_turn(1, DISTRESS)
    assert (await harness.graph.aget_state(config)).values["escalation"] is not None
    state = turn_input(key, 2, "what is pressure?")
    async for _ in harness.graph.astream(
        state, config, interrupt_before=["input_guard"], durability="sync"
    ):
        pass
    values = (await harness.graph.aget_state(config)).values
    assert values["update_id"] == 2
    assert values["escalation"] is None
    assert values["input_outcome"] is None
    assert values["reply_text"] == ""
    assert values["delivered"] is False


async def test_abandon_does_not_read_another_updates_unfinished_turn_as_its_own(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Update 1 sent its reply and waits at `commit`. Reading that state as update 2's would
    commit update 1 and leave update 2's escalation unwritten."""
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    first = entry(1, "what is pressure?")
    monkeypatch.setenv(FAULT_ENV, "1:9:commit")
    await inbox.receive(key, first)
    await inbox.begin_attempt(1)
    with pytest.raises(RuntimeError):
        await runner.run(key, first)
    monkeypatch.delenv(FAULT_ENV)
    await runner.abandon(key, entry(2, DISTRESS))
    (item,) = await escalations(harness.sessions)
    assert item.source_turn_id == keys.turn_id(key, 2, TurnRole.LEARNER, 0)
    assert await turn_rows(harness.sessions) == {
        (TurnRole.LEARNER, TurnStatus.DELIVERED),
        (TurnRole.SYSTEM, TurnStatus.UNDELIVERED),
    }


class FailingAbandon:
    def __init__(self, runner: TurnRunner, failures: int) -> None:
        self.runner = runner
        self.remaining = failures
        self.calls: list[float] = []

    async def __call__(self, learner_key: str, head: InboxEntry) -> None:
        self.calls.append(time.monotonic())
        if self.remaining:
            self.remaining -= 1
            raise RuntimeError("database unavailable")
        await self.runner.abandon(learner_key, head)


async def test_an_abandon_that_keeps_failing_backs_off_logs_errors_and_recovers(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    abandon = FailingAbandon(runner, failures=3)
    workers = Workers(inbox, runner.run, 1, FAST, 0.05, abandon=abandon)
    harness.failures.append(RuntimeError("502"))
    await inbox.receive(key, entry(1, DISTRESS))
    await inbox.receive(key, entry(2, "what is pressure?"))
    caplog.set_level(logging.ERROR)
    workers.notify(key)
    for _ in range(200):
        await asyncio.sleep(0.02)
        if len(abandon.calls) == 3:
            break
    assert await inbox.head(key) is not None
    assert await escalations(harness.sessions) == []
    harness.failures.clear()
    await wait_until_drained(inbox, key)
    await workers.close()
    gaps = [b - a for a, b in zip(abandon.calls, abandon.calls[1:], strict=False)]
    assert gaps[0] >= 0.05 and gaps[1] >= 0.1
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    expected = f"worker error learner={key} update_id=1 error=RuntimeError"
    assert errors.count(expected) == 3
    assert len(await escalations(harness.sessions)) == 1
    assert len(harness.delivered) == 1


async def test_the_error_backoff_stops_growing_at_its_ceiling(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def record_sleep(seconds: float) -> None:
        if seconds >= 1.0:
            delays.append(seconds)
            seconds = 0
        await real_sleep(seconds)

    monkeypatch.setattr(workers_module.asyncio, "sleep", record_sleep)
    abandon = FailingAbandon(runner, failures=9)
    workers = Workers(inbox, runner.run, 1, FAST, 1.0, abandon=abandon)
    harness.failures.append(RuntimeError("502"))
    await inbox.receive(key, entry(1, DISTRESS))
    workers.notify(key)
    for _ in range(300):
        await real_sleep(0.02)
        if len(abandon.calls) > 9:
            break
    harness.failures.clear()
    await wait_until_drained(inbox, key)
    await workers.close()
    assert delays == [1, 2, 4, 8, 16, 32, 60, 60, 60]
