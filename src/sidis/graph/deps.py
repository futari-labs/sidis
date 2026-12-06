from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.graph.state import TurnState

Deliver = Callable[[str, str], Awaitable[bool]]
CommitNode = Callable[[TurnState], Awaitable[TurnState]]


@dataclass(frozen=True)
class GraphDeps:
    """`tutor_sessions` is read-only. `commit` owns its own `sidis_commit` connection."""

    tutor_sessions: async_sessionmaker
    commit: CommitNode
    deliver: Deliver
    reply_max_chars: int = 4000
    input_max_chars: int = 4000
    recursion_limit: int = 25
    probe_load_state_write: bool = False
