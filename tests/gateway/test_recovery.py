import asyncio
import logging
import multiprocessing
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import redis.asyncio as aioredis
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.crashpoints import ENV_VAR, FAIL_TURN_ENV_VAR
from sidis.db.engine import make_engine
from sidis.db.models import ConversationTurn, SentinelReview, TurnRole
from sidis.db.session import Role, role_url
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.recovery import Complete, Decision, Resume, Start, ThreadView, recover
from sidis.gateway.turns import TurnRunner
from sidis.graph.build import NODE_NAMES, build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.commit import open_commit
from sidis.graph.deps import GraphDeps
from tests.conftest import REDIS_PREFIX
from tests.graph.conftest import Harness, harness, split_role_graph  # noqa: F401

CRASH_EXIT = 137
RECEIVED_AT = "2026-01-01T00:00:00+00:00"
MAX_ATTEMPTS = 4
AFTER_SEND_WRITES = "after_send_writes"


def exit_after_send_writes(saver: AsyncPostgresSaver) -> None:
    """Exit once `send`'s writes are saved and before the checkpoint after `send` is saved."""
    saved = asyncio.Event()
    put_writes, put = saver.aput_writes, saver.aput

    async def aput_writes(
        config: RunnableConfig, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = ""
    ) -> None:
        await put_writes(config, writes, task_id, task_path)
        if any(channel == "delivered" for channel, _ in writes):
            saved.set()

    async def aput(
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        if "delivered" in new_versions:
            await saved.wait()
            os._exit(CRASH_EXIT)
        return await put(config, checkpoint, metadata, new_versions)

    saver.aput_writes = aput_writes
    saver.aput = aput


def crash_turn(database_url: str, learner_key: str, update_id: int, point: str, sends: str) -> None:
    """Run one turn in this process until it exits at `point`, like the bot does."""
    if point != AFTER_SEND_WRITES:
        os.environ[ENV_VAR] = f"{point}:{update_id}"
    out = open(sends, "a", buffering=1)

    async def deliver(key: str, text: str) -> bool:
        out.write(f"{key}\n")
        return True

    async def run() -> None:
        tutor = make_engine(role_url(database_url, Role.TUTOR))
        async with (
            open_checkpointer(role_url(database_url, Role.CHECKPOINT)) as saver,
            open_commit(role_url(database_url, Role.COMMIT)) as commit,
        ):
            if point == AFTER_SEND_WRITES:
                exit_after_send_writes(saver)
            deps = GraphDeps(
                tutor_sessions=async_sessionmaker(tutor), commit=commit, deliver=deliver
            )
            graph = build_graph(deps, saver)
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
    typing: bool = True
    last_attempt: bool = False


ROWS = [
    Row("after_receipt", 2, Start()),
    Row("after_input_checkpoint", 1, Resume()),
    Row("after_input_checkpoint", 2, Resume()),
    Row("mid_graph", 2, Resume()),
    Row("during_send", 2, Resume(), replies=2),
    Row(AFTER_SEND_WRITES, 2, Resume(), typing=False),
    Row(AFTER_SEND_WRITES, 2, Resume(), typing=False, last_attempt=True),
    Row("after_send", 2, Resume(), typing=False),
    Row("after_send", 2, Resume(), typing=False, last_attempt=True),
    Row("after_commit_tx", 2, Resume(), typing=False),
    Row("before_inbox_ack", 2, Complete(), typing=False),
]
GRAPH_CRASH_POINTS = (
    "after_input_checkpoint",
    "mid_graph",
    "during_send",
    AFTER_SEND_WRITES,
    "after_send",
    "after_commit_tx",
)


async def no_typing(_: str) -> None:
    return None


async def row_counts(sessions: async_sessionmaker) -> tuple[int, int, int]:
    async with sessions() as session:
        turns = select(func.count()).select_from(ConversationTurn)
        learner = await session.scalar(turns.where(ConversationTurn.role == TurnRole.LEARNER))
        teacher = await session.scalar(turns.where(ConversationTurn.role == TurnRole.TEACHER))
        reviews = await session.scalar(select(func.count()).select_from(SentinelReview))
    return learner or 0, teacher or 0, reviews or 0


def row_id(row: Row) -> str:
    return f"{row.point}-turn{row.update_id}" + ("-last-attempt" if row.last_attempt else "")


@pytest.mark.parametrize("row", ROWS, ids=[row_id(r) for r in ROWS])
async def test_recovery_over_real_crash_snapshots(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    database_url: str,
    role_sessions: Callable[[Role], async_sessionmaker],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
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

    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    await inbox.receive(learner_key, head)
    for _ in range(MAX_ATTEMPTS if row.last_attempt else 0):
        await inbox.begin_attempt(row.update_id)
    typed: list[str] = []

    async def typing(key: str) -> None:
        typed.append(key)

    caplog.set_level(logging.INFO, logger="sidis.gateway.turns")
    gateway_sessions = role_sessions(Role.GATEWAY)
    await TurnRunner(harness.graph, inbox, gateway_sessions, typing, MAX_ATTEMPTS).recover_all()
    assert set(re.findall(r"node=(\w+) ", caplog.text)) <= set(NODE_NAMES)

    replies = len(harness.delivered) - replies_before + len(sends.read_text().splitlines())
    assert replies == row.replies
    assert typed == ([learner_key] if row.typing else [])
    turns = row.update_id
    assert await row_counts(harness.sessions) == (turns, turns, turns)
    assert await inbox.learners() == []
    final = ThreadView.from_snapshot(await harness.graph.aget_state(config))
    assert recover(head, final) == Complete()


async def test_a_crash_run_recovers_an_input_checkpoint_crash(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    database_url: str,
    role_sessions: Callable[[Role], async_sessionmaker],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    learner_key = harness.learner.learner_key
    sends = tmp_path / "sends"
    sends.touch()
    child = multiprocessing.get_context("spawn").Process(
        target=crash_turn,
        args=(database_url, learner_key, 1, "after_input_checkpoint", str(sends)),
    )
    child.start()
    await asyncio.to_thread(child.join, 60)
    assert child.exitcode == CRASH_EXIT

    monkeypatch.setenv(ENV_VAR, "after_send:2")
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    await inbox.receive(learner_key, InboxEntry(1, "hi", RECEIVED_AT))

    async def deliver(key: str, text: str) -> bool:
        harness.delivered.append((key, text))
        return True

    async with split_role_graph(database_url, role_sessions, deliver) as graph:
        gateway_sessions = role_sessions(Role.GATEWAY)
        runner = TurnRunner(graph, inbox, gateway_sessions, no_typing, MAX_ATTEMPTS)
        await asyncio.wait_for(runner.recover_all(), 30)

    assert len(harness.delivered) + len(sends.read_text().splitlines()) == 1
    assert await row_counts(harness.sessions) == (1, 1, 1)
    assert await inbox.learners() == []


def test_a_missing_thread_starts_the_turn() -> None:
    assert recover(InboxEntry(5, "hi", RECEIVED_AT), None) == Start()


async def test_a_message_after_an_abandoned_turn_starts_its_own_turn(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    role_sessions: Callable[[Role], async_sessionmaker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FAIL_TURN_ENV_VAR, "4:99")
    learner_key = harness.learner.learner_key
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    gateway_sessions = role_sessions(Role.GATEWAY)
    runner = TurnRunner(harness.graph, inbox, gateway_sessions, no_typing, MAX_ATTEMPTS)
    await inbox.receive(learner_key, InboxEntry(4, "abandoned", RECEIVED_AT))
    for _ in range(MAX_ATTEMPTS + 1):
        await runner.recover_all()
    assert await inbox.learners() == []

    config = {"configurable": {"thread_id": learner_key}}
    abandoned = ThreadView.from_snapshot(await harness.graph.aget_state(config))
    assert (abandoned.update_id, abandoned.tasks) == (4, ("teacher",))
    head = InboxEntry(5, "new", RECEIVED_AT)
    assert recover(head, abandoned) == Start()

    await inbox.receive(learner_key, head)
    await runner.recover_all()
    assert len(harness.delivered) == 1
    assert await row_counts(harness.sessions) == (1, 1, 1)
    assert await inbox.learners() == []
    final = await harness.graph.aget_state(config)
    assert final.values["update_id"] == 5
    assert recover(head, ThreadView.from_snapshot(final)) == Complete()


@pytest.mark.parametrize("crash_at", [None, "mid_graph:1"], ids=["unset", "set"])
async def test_only_a_crash_run_wraps_the_saver(
    database_url: str, monkeypatch: pytest.MonkeyPatch, crash_at: str | None
) -> None:
    if crash_at is None:
        monkeypatch.delenv(ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(ENV_VAR, crash_at)
    async with open_checkpointer(role_url(database_url, Role.CHECKPOINT)) as saver:
        assert (type(saver) is AsyncPostgresSaver) is (crash_at is None)
