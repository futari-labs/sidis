from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

POOL_SIZE = 4
MAX_OVERFLOW = 4


def make_engine(database_url: str) -> AsyncEngine:
    """Measured use is at most 4 connections checked out per role pool.

    The bot opens three of these pools and the checkpointer's 10, so its worst case is
    3 * (POOL_SIZE + MAX_OVERFLOW) + 10 = 34 connections, under the 40 budget on a shared cluster.
    """
    return create_async_engine(
        database_url,
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        pool_pre_ping=True,
        hide_parameters=True,
    )


def make_sessions(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


def psycopg_conninfo(database_url: str) -> str:
    return make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)
