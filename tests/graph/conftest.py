from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
from langgraph.pregel import Pregel
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import Enrolment, enrol_synthetic
from sidis.db.seed import seed_synthetic_chunk
from sidis.graph.build import build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.deps import GraphDeps


@dataclass
class Harness:
    graph: Pregel
    sessions: async_sessionmaker
    delivered: list[tuple[str, str]] = field(default_factory=list)
    learner: Enrolment | None = None

    async def run_turn(self, update_id: int, text: str) -> list[str]:
        assert self.learner is not None
        config = {"configurable": {"thread_id": self.learner.learner_key}}
        nodes: list[str] = []
        state = {"learner_key": self.learner.learner_key, "update_id": update_id, "text": text}
        async for update in self.graph.astream(
            state, config, stream_mode="updates", durability="sync"
        ):
            nodes.extend(update)
        return nodes


@pytest.fixture
async def harness(database_url: str, sessions: async_sessionmaker) -> AsyncIterator[Harness]:
    await seed_synthetic_chunk(sessions)
    delivered: list[tuple[str, str]] = []

    async def deliver(learner_key: str, text: str) -> bool:
        delivered.append((learner_key, text))
        return True

    async with open_checkpointer(database_url) as checkpointer:
        graph = build_graph(GraphDeps(sessions=sessions, deliver=deliver), checkpointer)
        h = Harness(graph=graph, sessions=sessions, delivered=delivered)
        h.learner = await enrol_synthetic(sessions)
        yield h
