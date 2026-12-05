import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

import psycopg
import pytest
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import Enrolment, enrol_synthetic
from sidis.db.seed import seed_synthetic_chunk
from sidis.db.session import Role, role_url
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.graph.build import build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.commit import open_commit
from sidis.graph.deps import GraphDeps
from sidis.review.prune import CheckpointPruner
from tests.conftest import REDIS_PREFIX, TEST_DB

CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")


@dataclass
class Rig:
    graph: object
    sessions: async_sessionmaker
    inbox: Inbox
    pruner: CheckpointPruner
    held: set[str] = field(default_factory=set)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: list[asyncio.Task] = field(default_factory=list)

    async def enrol(self) -> Enrolment:
        return await enrol_synthetic(self.sessions)

    async def run_turn(self, learner: Enrolment, update_id: int) -> None:
        config = {"configurable": {"thread_id": learner.learner_key}}
        state = {"learner_key": learner.learner_key, "update_id": update_id, "text": "hi"}
        async for _ in self.graph.astream(  # type: ignore[attr-defined]
            state, config, stream_mode="updates", durability="sync"
        ):
            pass

    async def hold_turn(self, learner: Enrolment, update_id: int) -> None:
        """Start a turn whose `send` blocks, and wait until its state says `send` is next."""
        self.held.add(learner.learner_key)
        self.tasks.append(asyncio.create_task(self.run_turn(learner, update_id)))
        config = {"configurable": {"thread_id": learner.learner_key}}
        for _ in range(200):
            snapshot = await self.graph.aget_state(config)  # type: ignore[attr-defined]
            if tuple(snapshot.next) == ("send",):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("turn never reached send")

    async def add_inbox(self, learner: Enrolment, update_id: int) -> None:
        entry = InboxEntry(update_id=update_id, text="hi", received_at="2026-01-01T00:00:00+00:00")
        await self.inbox.receive(learner.learner_key, entry)


def checkpoint_threads() -> set[str]:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        return {r[0] for r in conn.execute("SELECT thread_id FROM langgraph.checkpoints")}


def checkpoint_rows() -> dict[str, int]:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        return {
            table: conn.execute(f"SELECT count(*) FROM langgraph.{table}").fetchone()[0]  # type: ignore[index]
            for table in CHECKPOINT_TABLES
        }


def learner_table_counts() -> dict[str, int]:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        names = conn.execute(
            "SELECT schemaname || '.' || tablename FROM pg_tables "
            "WHERE schemaname IN ('public', 'identity', 'raw') AND tablename <> 'alembic_version'"
        ).fetchall()
        return {
            name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]  # type: ignore[index]
            for (name,) in names
        }


@pytest.fixture
async def rig(
    database_url: str,
    sessions: async_sessionmaker,
    role_sessions: Callable[[Role], async_sessionmaker],
    redis_client: aioredis.Redis,
) -> AsyncIterator[Rig]:
    await seed_synthetic_chunk(sessions)
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    holder: dict[str, Rig] = {}

    async def deliver(learner_key: str, text: str) -> None:
        rig = holder["rig"]
        if learner_key in rig.held:
            await rig.release.wait()

    async with (
        open_checkpointer(role_url(database_url, Role.CHECKPOINT)) as saver,
        open_commit(role_url(database_url, Role.COMMIT)) as commit,
    ):
        deps = GraphDeps(tutor_sessions=role_sessions(Role.TUTOR), commit=commit, deliver=deliver)
        graph = build_graph(deps, saver)
        pruner = CheckpointPruner(saver.conn, inbox, min_age_seconds=0)  # type: ignore[arg-type]
        rig = Rig(graph, sessions, inbox, pruner)
        holder["rig"] = rig
        yield rig
        rig.release.set()
        for task in rig.tasks:
            task.cancel()
        await asyncio.gather(*rig.tasks, return_exceptions=True)
