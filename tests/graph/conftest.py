from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langgraph.pregel import Pregel
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import Enrolment, enrol_synthetic
from sidis.db.seed import seed_synthetic_chunk
from sidis.db.session import Role, role_url
from sidis.graph.build import build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.commit import open_commit
from sidis.graph.deps import Deliver, GraphDeps
from sidis.graph.state import turn_input


@dataclass
class Harness:
    graph: Pregel
    sessions: async_sessionmaker
    delivered: list[tuple[str, str]] = field(default_factory=list)
    learner: Enrolment | None = None
    failures: list[Exception] = field(default_factory=list)
    """While this list holds an exception, `deliver` raises it instead of delivering."""

    async def run_turn(self, update_id: int, text: str) -> list[str]:
        assert self.learner is not None
        config = {"configurable": {"thread_id": self.learner.learner_key}}
        nodes: list[str] = []
        state = turn_input(self.learner.learner_key, update_id, text)
        async for update in self.graph.astream(
            state, config, stream_mode="updates", durability="sync"
        ):
            nodes.extend(update)
        return nodes


@asynccontextmanager
async def split_role_graph(
    database_url: str,
    role_sessions: Callable[[Role], async_sessionmaker],
    deliver: Deliver,
    callbacks: Sequence[BaseCallbackHandler] = (),
) -> AsyncIterator[Pregel]:
    async with (
        open_checkpointer(role_url(database_url, Role.CHECKPOINT)) as checkpointer,
        open_commit(role_url(database_url, Role.COMMIT)) as commit,
    ):
        deps = GraphDeps(tutor_sessions=role_sessions(Role.TUTOR), commit=commit, deliver=deliver)
        yield build_graph(deps, checkpointer, callbacks)


@pytest.fixture
async def harness(
    database_url: str,
    sessions: async_sessionmaker,
    role_sessions: Callable[[Role], async_sessionmaker],
) -> AsyncIterator[Harness]:
    await seed_synthetic_chunk(sessions)
    delivered: list[tuple[str, str]] = []
    failures: list[Exception] = []

    async def deliver(learner_key: str, text: str) -> bool:
        if failures:
            raise failures[0]
        delivered.append((learner_key, text))
        return True

    async with split_role_graph(database_url, role_sessions, deliver) as graph:
        h = Harness(graph=graph, sessions=sessions, delivered=delivered, failures=failures)
        h.learner = await enrol_synthetic(sessions)
        yield h
