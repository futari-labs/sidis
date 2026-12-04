from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import async_sessionmaker

Deliver = Callable[[str, str], Awaitable[None]]


@dataclass(frozen=True)
class GraphDeps:
    sessions: async_sessionmaker
    deliver: Deliver
    reply_max_chars: int = 4000
    recursion_limit: int = 25
