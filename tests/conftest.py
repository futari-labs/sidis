from collections.abc import AsyncIterator, Iterator

import psycopg
import pytest
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from tools.live import dbenv

from sidis.db.engine import make_engine, make_sessions

TEST_DB = f"sidis_test_{dbenv.worktree_name()}"
REDIS_PREFIX = f"test:{dbenv.worktree_name()}:"


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    dbenv.create_database(TEST_DB)
    dbenv.migrate(TEST_DB)
    yield dbenv.database_url(TEST_DB)
    dbenv.drop_database(TEST_DB)


def truncate_all() -> None:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        rows = conn.execute(
            "SELECT schemaname || '.' || tablename FROM pg_tables "
            "WHERE schemaname IN ('public', 'identity', 'raw', 'langgraph') "
            "AND tablename NOT IN ('alembic_version', 'checkpoint_migrations')"
        ).fetchall()
        if rows:
            conn.execute("TRUNCATE " + ", ".join(r[0] for r in rows) + " CASCADE")


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    truncate_all()
    eng = make_engine(database_url)
    yield eng
    await eng.dispose()


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker:
    return make_sessions(engine)


@pytest.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    client = aioredis.from_url("redis://127.0.0.1:6379/0", decode_responses=True)
    await delete_prefixed(client)
    yield client
    await delete_prefixed(client)
    await client.aclose()


async def delete_prefixed(client: aioredis.Redis) -> None:
    async for key in client.scan_iter(f"{REDIS_PREFIX}*"):
        await client.delete(key)
