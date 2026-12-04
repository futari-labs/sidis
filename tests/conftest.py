from collections.abc import AsyncIterator, Iterator

import psycopg
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from tools.live import dbenv

from sidis.db.engine import make_engine, make_sessions

TEST_DB = f"sidis_test_{dbenv.worktree_name()}"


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
