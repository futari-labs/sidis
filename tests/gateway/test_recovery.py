import asyncio
import multiprocessing
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
import redis.asyncio as aioredis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.crashpoints import ENV_VAR
from sidis.db.engine import make_engine
from sidis.db.models import ConversationTurn, SentinelReview, TurnRole
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.recovery import Complete, Decision, Resume, Start, ThreadView, recover
from sidis.gateway.turns import TurnRunner
from sidis.graph.build import build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.deps import GraphDeps
from tests.conftest import REDIS_PREFIX
from tests.graph.conftest import Harness, harness  # noqa: F401

CRASH_EXIT = 137
RECEIVED_AT = "2026-01-01T00:00:00+00:00"


def crash_turn(database_url: str, learner_key: str, update_id: int, point: str, sends: str) -> None:
    """Run one turn in this process until it exits at `point`, like the bot does."""
    os.environ[ENV_VAR] = f"{point}:{update_id}"
    out = open(sends, "a", buffering=1)

    async def deliver(key: str, text: str) -> bool:
        out.write(f"{key}\n")
        return True

    async def run() -> None:
        engine = make_engine(database_url)
        async with open_checkpointer(database_url) as saver:
            graph = build_graph(GraphDeps(async_sessionmaker(engine), deliver), saver)
            state = {"learner_key": learner_key, "update_id": update_id, "text": "hi"}
            config = {"configurable": {"thread_id": learner_key}}
            async for _ in graph.astream(state, config, durability="sync"):
                pass

    asyncio.run(run())


@dataclass(frozen=True)
class Row:
    """A crash at `point` while turn `update_id` runs, after `update_id - 1` finished turns."""

    point: str
    update_id: int
    decision: Decision
    replies: int = 1


ROWS = [
    Row("after_receipt", 2, Start()),
    Row("after_input_checkpoint", 1, Resume()),
    Row("after_input_checkpoint", 2, Resume()),
    Row("mid_graph", 2, Resume()),
    Row("during_send", 2, Resume(), replies=2),
    Row("after_send", 2, Resume()),
    Row("after_commit_tx", 2, Resume()),
    Row("before_inbox_ack", 2, Complete()),
]
GRAPH_CRASH_POINTS = {"after_input_checkpoint", "mid_graph", "during_send", "after_send"}
GRAPH_CRASH_POINTS |= {"after_commit_tx"}


async def no_typing(_: str) -> None:
    return None


async def row_counts(sessions: async_sessionmaker) -> tuple[int, int, int]:
    async with sessions() as session:
        turns = select(func.count()).select_from(ConversationTurn)
        learner = await session.scalar(turns.where(ConversationTurn.role == TurnRole.LEARNER))
        teacher = await session.scalar(turns.where(ConversationTurn.role == TurnRole.TEACHER))
        reviews = await session.scalar(select(func.count()).select_from(SentinelReview))
    return learner or 0, teacher or 0, reviews or 0


@pytest.mark.parametrize("row", ROWS, ids=[f"{r.point}-turn{r.update_id}" for r in ROWS])
async def test_recovery_over_real_crash_snapshots(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    database_url: str,
    tmp_path: Path,
    row: Row,
) -> None:
    learner_key = harness.learner.learner_key
    for update_id in range(1, row.update_id):
        await harness.run_turn(update_id, "hi")
    replies_before = len(harness.delivered)
    sends = tmp_path / "sends"
    sends.touch()
    if row.point in GRAPH_CRASH_POINTS:
        child = multiprocessing.get_context("spawn").Process(
            target=crash_turn,
            args=(database_url, learner_key, row.update_id, row.point, str(sends)),
        )
        child.start()
        await asyncio.to_thread(child.join, 60)
        assert child.exitcode == CRASH_EXIT
    elif row.point == "before_inbox_ack":
        await harness.run_turn(row.update_id, "hi")

    config = {"configurable": {"thread_id": learner_key}}
    snapshot = await harness.graph.aget_state(config)
    if row.point == "after_input_checkpoint":
        assert snapshot.metadata["source"] == "input"
        assert snapshot.next == ()
        assert snapshot.values["update_id"] == row.update_id
    head = InboxEntry(row.update_id, "hi", RECEIVED_AT)
    assert recover(head, ThreadView.from_snapshot(snapshot)) == row.decision

    inbox = Inbox(redis_client, REDIS_PREFIX)
    await inbox.receive(learner_key, head)
    await TurnRunner(harness.graph, inbox, no_typing, 4).recover_all()

    replies = len(harness.delivered) - replies_before + len(sends.read_text().splitlines())
    assert replies == row.replies
    turns = row.update_id
    assert await row_counts(harness.sessions) == (turns, turns, turns)
    assert await inbox.learners() == []
    final = ThreadView.from_snapshot(await harness.graph.aget_state(config))
    assert recover(head, final) == Complete()


def test_a_missing_thread_starts_the_turn() -> None:
    assert recover(InboxEntry(5, "hi", RECEIVED_AT), None) == Start()
