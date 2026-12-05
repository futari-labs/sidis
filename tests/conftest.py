from collections.abc import AsyncIterator, Callable, Iterator

import psycopg
import pytest
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from tools.live import dbenv

from sidis.db.engine import make_engine, make_sessions
from sidis.db.session import Role, role_url
from tests.acl import acl_changes, acls

TEST_DB = f"sidis_test_{dbenv.worktree_name()}"
REDIS_PREFIX = f"test:{dbenv.worktree_name()}:"

# What the migrations set, taken once the test database exists. Roles are cluster-wide and a later
# migration in a scratch database resets a role attribute, so each test is checked against it as
# well as the whole session. The test that first leaves a new difference fails, and a test that
# only inherits that difference does not.
migrated_acls: list[tuple[str, ...]] | None = None
reported_acls: list[tuple[str, ...]] | None = None


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    global migrated_acls, reported_acls
    dbenv.create_database(TEST_DB)
    try:
        dbenv.migrate(TEST_DB)
        migrated_acls = reported_acls = acls(TEST_DB)
        yield dbenv.database_url(TEST_DB)
        now = acls(TEST_DB)
        assert now == migrated_acls, f"the run changed the ACLs: {acl_changes(migrated_acls, now)}"
    finally:
        migrated_acls = reported_acls = None
        dbenv.drop_database(TEST_DB)


@pytest.fixture(autouse=True)
def test_leaves_the_acls_as_migrated() -> Iterator[None]:
    global reported_acls
    yield
    if migrated_acls is not None:
        now = acls(TEST_DB)
        if now != reported_acls:
            reported_acls = now
            if now != migrated_acls:
                changes = acl_changes(migrated_acls, now)
                pytest.fail(f"this test left the ACLs different from the migrations: {changes}")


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
    client = aioredis.from_url("redis://127.0.0.1:6379/0", decode_responses=True)
    await delete_prefixed(client)
    yield client
    await delete_prefixed(client)
    await client.aclose()


async def delete_prefixed(client: aioredis.Redis) -> None:
    async for key in client.scan_iter(f"{REDIS_PREFIX}*"):
        await client.delete(key)
