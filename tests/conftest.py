import os
from collections.abc import AsyncIterator, Callable, Iterator

import psycopg
import pytest
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from tools.live import dbenv
from tools.live.env import REDIS_URL

from sidis.crashpoints import TEST_MARKERS_ENV_VAR
from sidis.db.engine import make_engine, make_sessions
from sidis.db.session import Role, role_url
from tests.acl import ROLES, AclGuard, Scope, serialize_cluster_changes

TEST_DB = f"sidis_test_{dbenv.worktree_name()}"
REDIS_PREFIX = f"test:{dbenv.worktree_name()}:"

RUN_SCOPE = Scope(ROLES, TEST_DB, prefix=os.path.commonprefix(ROLES))


def pytest_configure(config: pytest.Config) -> None:
    serialize_cluster_changes()
    config.pluginmanager.register(AclGuard(RUN_SCOPE), "acl-guard")


@pytest.fixture(autouse=True)
def test_markers_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests use the stub markers as fixtures. tests/guards/test_markers.py unsets this."""
    monkeypatch.setenv(TEST_MARKERS_ENV_VAR, "1")


@pytest.fixture(scope="session")
def acl_guard(request: pytest.FixtureRequest) -> AclGuard:
    return request.config.pluginmanager.get_plugin("acl-guard")  # type: ignore[return-value]


@pytest.fixture(scope="session")
def database_url(acl_guard: AclGuard) -> Iterator[str]:
    def create() -> None:
        dbenv.create_database(TEST_DB)
        dbenv.migrate(TEST_DB)

    try:
        with acl_guard.watching_database(create):
            yield dbenv.database_url(TEST_DB)
    finally:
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
async def role_sessions(
    database_url: str, engine: AsyncEngine
) -> AsyncIterator[Callable[[Role], async_sessionmaker]]:
    """Sessions that log in as a database role, to prove what that role may do."""
    engines: list[AsyncEngine] = []

    def make(role: Role) -> async_sessionmaker:
        role_engine = make_engine(role_url(database_url, role))
        engines.append(role_engine)
        return make_sessions(role_engine)

    yield make
    for role_engine in engines:
        await role_engine.dispose()


@pytest.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    client = aioredis.from_url(REDIS_URL, decode_responses=True)
    await delete_prefixed(client)
    yield client
    await delete_prefixed(client)
    await client.aclose()


async def delete_prefixed(client: aioredis.Redis) -> None:
    async for key in client.scan_iter(f"{REDIS_PREFIX}*"):
        await client.delete(key)
