"""A Sentinel ESCALATE pending on an abandoned turn is committed, wherever the turn failed after
`escalate` proposed it, and never leaks into another turn."""

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db import keys
from sidis.db.models import (
    ConversationTurn,
    EscalationSeverity,
    EscalationSource,
    SentinelReview,
    TurnRole,
    TurnStatus,
    TurnText,
)
from sidis.gateway.inbox import Inbox
from sidis.prompts import load_fixed_reply
from sidis.sentinel.stub import verdicts_marker
from sidis.teacher.stub import STUB_REPLY
from tests.conftest import REDIS_PREFIX
from tests.gateway.test_abandon import entry, escalations, runner_for
from tests.gateway.test_abandon_paths import FAULT_ENV, drain
from tests.graph.conftest import Harness, harness  # noqa: F401

FALLBACK = load_fixed_reply("fallback").text
ESCALATE = f"hello {verdicts_marker('ESCALATE')}"
REVISE_THEN_ESCALATE = f"hello {verdicts_marker('REVISE', 'ESCALATE')}"
REVISE_REVISE_ESCALATE = f"hello {verdicts_marker('REVISE', 'REVISE', 'ESCALATE')}"
ALWAYS_REVISE = f"hello {verdicts_marker('REVISE', 'REVISE', 'REVISE')}"


async def bodies(sessions: async_sessionmaker) -> set[tuple[TurnRole, TurnStatus, str]]:
    async with sessions() as session:
        rows = (
            await session.execute(
                select(ConversationTurn.role, ConversationTurn.turn_status, TurnText.body).join(
                    TurnText, TurnText.turn_id == ConversationTurn.turn_id
                )
            )
        ).all()
    return {(role, status, body) for role, status, body in rows}


async def review_ids(sessions: async_sessionmaker) -> set:
    async with sessions() as session:
        return set(await session.scalars(select(SentinelReview.review_id)))


@pytest.mark.parametrize("node", ["escalate", "fallback", "output_guard", "send", "commit"])
@pytest.mark.parametrize(
    ("text", "revision"),
    [(ESCALATE, 0), (REVISE_THEN_ESCALATE, 1), (REVISE_REVISE_ESCALATE, 2)],
    ids=["draft0", "draft1", "draft2"],
)
async def test_an_escalated_turn_that_fails_after_escalate_yields_exactly_one_item(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
    node: str,
    text: str,
    revision: int,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    monkeypatch.setenv(FAULT_ENV, f"1:9:{node}")
    await inbox.receive(key, entry(1, text))
    await drain(inbox, runner, key)
    (item,) = await escalations(harness.sessions)
    assert item.source is EscalationSource.SENTINEL_ESCALATE
    assert item.severity is EscalationSeverity.DIGEST
    assert item.review_id == keys.review_id(key, 1, revision)
    assert item.review_id in await review_ids(harness.sessions)
    reply = TurnStatus.DELIVERED if node == "commit" else TurnStatus.UNDELIVERED
    rows = await bodies(harness.sessions)
    assert (TurnRole.SYSTEM, reply, FALLBACK) in rows
    drafts = [STUB_REPLY if n == 0 else f"{STUB_REPLY} (revision {n})" for n in range(revision + 1)]
    assert {row for row in rows if row[0] is TurnRole.TEACHER} == {
        (TurnRole.TEACHER, TurnStatus.REJECTED, body) for body in drafts
    }
    assert len(rows) == len(drafts) + 2
    assert len(harness.delivered) == (1 if node == "commit" else 0)
    assert await inbox.learners() == []


@pytest.mark.parametrize("node", ["input_guard", "load_state", "teacher", "sentinel"])
async def test_a_turn_that_fails_before_its_review_exists_commits_nothing(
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
    await inbox.receive(key, entry(1, ESCALATE))
    await drain(inbox, runner, key)
    assert await escalations(harness.sessions) == []
    assert await bodies(harness.sessions) == set()
    assert harness.delivered == []


@pytest.mark.parametrize("node", ["fallback", "output_guard", "send", "commit"])
async def test_a_revise_limit_turn_that_fails_keeps_pr_24_behaviour(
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
    await inbox.receive(key, entry(1, ALWAYS_REVISE))
    await drain(inbox, runner, key)
    assert await escalations(harness.sessions) == []
    assert await bodies(harness.sessions) == set()
    assert await inbox.learners() == []


@pytest.mark.parametrize("node", ["input_guard", "load_state", "teacher", "output_guard", "send"])
async def test_an_ordinary_turn_after_an_escalated_one_never_inherits_its_escalation(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
    node: str,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    await harness.run_turn(1, ESCALATE)
    before = await bodies(harness.sessions)
    monkeypatch.setenv(FAULT_ENV, f"2:9:{node}")
    await inbox.receive(key, entry(2, "what is pressure?"))
    await drain(inbox, runner, key)
    (item,) = await escalations(harness.sessions)
    assert item.source_turn_id == keys.turn_id(key, 1, TurnRole.LEARNER, 0)
    assert await bodies(harness.sessions) == before


async def test_abandon_does_not_read_an_earlier_updates_proposal_as_its_own(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Update 1 escalated and failed at `send`. Update 2 was never started: its abandon must not
    commit update 1's proposal under update 2."""
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    first = entry(1, ESCALATE)
    monkeypatch.setenv(FAULT_ENV, "1:9:send")
    await inbox.receive(key, first)
    await inbox.begin_attempt(1)
    with pytest.raises(RuntimeError):
        await runner.run(key, first)
    monkeypatch.delenv(FAULT_ENV)
    await runner.abandon(key, entry(2, "what is pressure?"))
    assert await escalations(harness.sessions) == []
    assert await bodies(harness.sessions) == set()


async def test_a_learners_second_escalated_turn_that_fails_at_escalate_gets_its_own_item(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert harness.learner is not None
    key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    runner = runner_for(harness, inbox)
    await harness.run_turn(1, ESCALATE)
    monkeypatch.setenv(FAULT_ENV, "2:9:escalate")
    await inbox.receive(key, entry(2, ESCALATE))
    await drain(inbox, runner, key)
    items = await escalations(harness.sessions)
    assert {item.escalation_id for item in items} == {
        keys.escalation_id(key, update_id, EscalationSource.SENTINEL_ESCALATE.value)
        for update_id in (1, 2)
    }
    assert {item.review_id for item in items} == {keys.review_id(key, n, 0) for n in (1, 2)}
    assert len(items) == 2
    assert await inbox.learners() == []
