from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

POOL_SIZE = 4
MAX_OVERFLOW = 4


def make_engine(
    database_url: str,
    *,
    pool_size: int = POOL_SIZE,
    max_overflow: int = MAX_OVERFLOW,
    connect_args: dict[str, str] | None = None,
) -> AsyncEngine:
    """Measured use is at most 4 connections checked out per role pool.

    The bot opens three of these pools, the checkpointer's 10 and the admin bot's 2, so its worst
    case is 3 * (POOL_SIZE + MAX_OVERFLOW) + 10 + 2 = 36 connections, under the 40 budget on a
    shared cluster.
    """
    return create_async_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args=connect_args or {},
    )


def make_sessions(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


def psycopg_conninfo(database_url: str) -> str:
    return make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)
