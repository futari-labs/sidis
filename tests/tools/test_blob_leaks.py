import ormsgpack
import psycopg
import pytest
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from sqlalchemy.ext.asyncio import AsyncEngine
from tools.live import blobs
from tools.live.blobs import checkpoint_blob_leaks

from sidis.db.session import Role, role_url
from sidis.graph.checkpoint import open_checkpointer
from tests.conftest import TEST_DB

TG_ID = 10_000_000_985_356
SERDE = JsonPlusSerializer()
INSERT_WRITE = (
    "INSERT INTO langgraph.checkpoint_writes "
    "(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, blob, task_path) "
    "VALUES ('probe', '', 'probe', 'probe', 0, 'probe', %s, %s, '')"
)
INSERT_BLOB = (
    "INSERT INTO langgraph.checkpoint_blobs "
    "(thread_id, checkpoint_ns, channel, version, type, blob) "
    "VALUES ('probe', '', 'probe', '1', %s, %s)"
)


@pytest.fixture(autouse=True)
async def checkpoint_tables(database_url: str, engine: AsyncEngine) -> None:
    async with open_checkpointer(role_url(database_url, Role.CHECKPOINT)):
        pass


def scan() -> list[str]:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        return checkpoint_blob_leaks(lambda sql: conn.execute(sql).fetchall(), [TG_ID])


def plant(sql: str, payload: object) -> None:
    type_, blob = SERDE.dumps_typed(payload)
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        conn.execute(sql, (type_, blob))


@pytest.mark.parametrize("sql", [INSERT_WRITE, INSERT_BLOB])
@pytest.mark.parametrize("payload", [{"chat_id": TG_ID}, {"chat_id": str(TG_ID)}, [[TG_ID]]])
async def test_scan_finds_an_id_planted_in_a_checkpoint_blob(
    engine: AsyncEngine, sql: str, payload: object
) -> None:
    assert scan() == []
    plant(sql, payload)
    assert len(scan()) == 1


async def test_the_old_text_scan_is_blind_to_the_same_plant(engine: AsyncEngine) -> None:
    plant(INSERT_WRITE, {"chat_id": TG_ID})
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        hits = conn.execute(
            "SELECT count(*) FROM langgraph.checkpoint_writes t WHERE t::text LIKE %s",
            (f"%{TG_ID}%",),
        ).fetchone()
    assert hits == (0,)
    assert scan() != []


async def test_undecodable_blob_falls_back_to_raw_bytes(engine: AsyncEngine) -> None:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        conn.execute(INSERT_WRITE, ("nonsense", f"xx{TG_ID}xx".encode()))
    assert len(scan()) == 1


async def test_undecodable_blob_with_a_msgpack_integer_is_reported(engine: AsyncEngine) -> None:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        conn.execute(INSERT_WRITE, ("unknown", ormsgpack.packb({"chat_id": TG_ID})))
    assert len(scan()) == 1


async def test_control_without_the_msgpack_fallback_misses_the_same_plant(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blobs, "msgpack_int_patterns", lambda tg_id: [])
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        conn.execute(INSERT_WRITE, ("unknown", ormsgpack.packb({"chat_id": TG_ID})))
    assert scan() == []
