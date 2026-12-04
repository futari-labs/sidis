import os
import uuid
from collections.abc import AsyncIterator

import psycopg
import pytest
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramNetworkError
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from tools.fake_telegram.server import FakeTelegram
from tools.live import dbenv

from sidis.admin.enrol import Enrolment, enrol_synthetic, revoke_identity
from sidis.db.models import ConversationTurn, SentinelReview, TurnCategory, TurnRole, TurnStatus
from sidis.db.models.records import TurnData
from sidis.db.rules import RuleId, scaffold_exposure_count, turn_relevance_is_valid
from sidis.db.seed import seed_synthetic_chunk
from sidis.gateway.handlers import make_deliver
from sidis.graph.build import build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.commit import make_commit
from sidis.graph.deps import GraphDeps
from sidis.sentinel.stub import REVISE_MARKER
from tests.graph.conftest import Harness


@pytest.fixture
async def refused(database_url: str, sessions: async_sessionmaker) -> AsyncIterator[Harness]:
    await seed_synthetic_chunk(sessions)
    attempts: list[tuple[str, str]] = []

    async def deliver(learner_key: str, text: str) -> bool:
        attempts.append((learner_key, text))
        return False

    async with open_checkpointer(database_url) as checkpointer:
        graph = build_graph(GraphDeps(sessions=sessions, deliver=deliver), checkpointer)
        h = Harness(graph=graph, sessions=sessions, delivered=attempts)
        h.learner = await enrol_synthetic(sessions)
        yield h


async def teacher_turns(sessions: async_sessionmaker) -> list[ConversationTurn]:
    async with sessions() as session:
        return list(
            await session.scalars(
                select(ConversationTurn).where(ConversationTurn.role == TurnRole.TEACHER)
            )
        )


async def test_refused_reply_is_committed_as_undelivered_and_not_relevant(
    refused: Harness,
) -> None:
    nodes = await refused.run_turn(1, "what is pressure?")
    assert nodes[-3:] == ["output_guard", "send", "commit"]
    [turn] = await teacher_turns(refused.sessions)
    assert turn.turn_status is TurnStatus.UNDELIVERED
    assert turn.pedagogically_relevant is False


async def test_only_the_final_draft_is_undelivered(refused: Harness) -> None:
    await refused.run_turn(1, f"hello {REVISE_MARKER}")
    statuses = sorted(t.turn_status for t in await teacher_turns(refused.sessions))
    assert statuses == [TurnStatus.REJECTED, TurnStatus.UNDELIVERED]
    async with refused.sessions() as session:
        assert len((await session.scalars(select(SentinelReview))).all()) == 2


async def test_post_send_checkpoint_holds_delivered(refused: Harness) -> None:
    await refused.run_turn(1, "hello")
    config = {"configurable": {"thread_id": refused.learner.learner_key}}
    snapshot = await refused.graph.aget_state(config)
    assert snapshot.values["delivered"] is False


async def test_missing_delivered_flag_commits_undelivered(sessions: async_sessionmaker) -> None:
    await seed_synthetic_chunk(sessions)
    learner = await enrol_synthetic(sessions)
    state = {
        "learner_key": learner.learner_key,
        "update_id": 1,
        "text": "hi",
        "chunk_id": None,
        "drafts": [{"revision": 0, "text": "a"}],
        "reviews": [
            {"revision_number": 0, "verdict": "APPROVE", "rule_ids": [], "revision_reason": None}
        ],
        "reply_text": "a",
    }
    await make_commit(sessions)(state)  # type: ignore[arg-type]
    [turn] = await teacher_turns(sessions)
    assert turn.turn_status is TurnStatus.UNDELIVERED
    assert turn.pedagogically_relevant is False


def turn_data(status: TurnStatus, relevant: bool) -> TurnData:
    return TurnData(
        turn_status=status,
        turn_category=TurnCategory.INSTRUCTIONAL_GUIDANCE,
        pedagogically_relevant=relevant,
    )


def test_rule_rejects_an_undelivered_turn_marked_relevant() -> None:
    violations = turn_relevance_is_valid(turn_data(TurnStatus.UNDELIVERED, True))
    assert {v.rule for v in violations} == {RuleId.ONLY_DELIVERED_RELEVANT}
    assert turn_relevance_is_valid(turn_data(TurnStatus.UNDELIVERED, False)) == []


def test_undelivered_turns_never_count_toward_exposure() -> None:
    turns = [turn_data(TurnStatus.UNDELIVERED, True), turn_data(TurnStatus.DELIVERED, True)]
    assert scaffold_exposure_count(turns) == 1


async def test_database_rejects_an_undelivered_turn_marked_relevant(refused: Harness) -> None:
    await refused.run_turn(1, "hello")
    [turn] = await teacher_turns(refused.sessions)
    with pytest.raises(IntegrityError) as raised:
        async with refused.sessions.begin() as session:
            row = await session.get(ConversationTurn, turn.turn_id)
            row.pedagogically_relevant = True
    assert "ck_turn_relevant_only_if_delivered" in str(raised.value)


def alembic_config(name: str) -> Config:
    os.environ["DATABASE_URL"] = dbenv.database_url(name)
    return Config(str(dbenv.ROOT / "alembic.ini"))


def insert_undelivered_turn(conn: psycopg.Connection) -> None:
    session_id = uuid.uuid4()
    conn.execute("INSERT INTO learner (learner_key) VALUES ('syn-undelivered')")
    conn.execute(
        "INSERT INTO session (session_id, learner_key) VALUES (%s, 'syn-undelivered')",
        (session_id,),
    )
    conn.execute(
        "INSERT INTO conversation_turn (turn_id, session_id, role, turn_status, turn_category,"
        " pedagogically_relevant, content_ref) VALUES (%s, %s, 'TEACHER', 'UNDELIVERED',"
        " 'TECHNICAL', false, 'ref')",
        (uuid.uuid4(), session_id),
    )


def turn_status_values(name: str) -> list[str]:
    with psycopg.connect(f"dbname={name}") as conn:
        rows = conn.execute(
            "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
            "WHERE t.typname = 'turn_status' ORDER BY e.enumsortorder"
        ).fetchall()
    return [r[0] for r in rows]


def test_migration_0003_round_trips_and_refuses_while_undelivered_rows_exist() -> None:
    name = f"sidis_undelivered_{dbenv.worktree_name()}"
    dbenv.create_database(name)
    previous = os.environ.get("DATABASE_URL")
    try:
        cfg = alembic_config(name)
        command.upgrade(cfg, "head")
        assert "UNDELIVERED" in turn_status_values(name)
        command.downgrade(cfg, "0002")
        assert turn_status_values(name) == ["DRAFT", "DELIVERED", "REJECTED"]
        command.upgrade(cfg, "head")
        assert "UNDELIVERED" in turn_status_values(name)
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            insert_undelivered_turn(conn)
        with pytest.raises(RuntimeError, match="UNDELIVERED"):
            command.downgrade(cfg, "0002")
        assert "UNDELIVERED" in turn_status_values(name)
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            conn.execute("DELETE FROM conversation_turn")
        command.downgrade(cfg, "0002")
        command.upgrade(cfg, "head")
        with psycopg.connect(f"dbname={name}") as conn:
            check = conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_turn_relevant_only_if_delivered'"
            ).fetchone()
        assert check is not None and "DELIVERED" in check[0]
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        dbenv.drop_database(name)


@pytest.fixture
async def fake() -> AsyncIterator[FakeTelegram]:
    server = FakeTelegram()
    await server.start()
    yield server
    await server.stop()


def bot_on(base_url: str) -> Bot:
    return Bot("123456:TEST", session=AiohttpSession(api=TelegramAPIServer.from_base(base_url)))


async def test_deliver_returns_true_when_telegram_accepts(
    fake: FakeTelegram, sessions: async_sessionmaker
) -> None:
    learner = await enrol_synthetic(sessions)
    bot = bot_on(fake.base_url)
    try:
        assert await make_deliver(bot, sessions)(learner.learner_key, "hi") is True
    finally:
        await bot.session.close()
    assert len(fake.sent_to(learner.telegram_user_id)) == 1


async def test_deliver_returns_false_without_calling_telegram_for_a_revoked_identity(
    fake: FakeTelegram, sessions: async_sessionmaker
) -> None:
    learner = await enrol_synthetic(sessions)
    await revoke_identity(sessions, learner.telegram_user_id)
    bot = bot_on(fake.base_url)
    try:
        assert await make_deliver(bot, sessions)(learner.learner_key, "hi") is False
    finally:
        await bot.session.close()
    assert fake.sent_messages() == []


async def test_deliver_returns_false_on_a_telegram_403(
    fake: FakeTelegram, sessions: async_sessionmaker
) -> None:
    learner: Enrolment = await enrol_synthetic(sessions)
    fake.block_chat(learner.telegram_user_id)
    bot = bot_on(fake.base_url)
    try:
        assert await make_deliver(bot, sessions)(learner.learner_key, "hi") is False
    finally:
        await bot.session.close()
    assert len(fake.sent_to(learner.telegram_user_id)) == 1


async def test_deliver_still_raises_on_other_errors(
    fake: FakeTelegram, sessions: async_sessionmaker
) -> None:
    learner = await enrol_synthetic(sessions)
    await fake.stop()
    bot = bot_on(fake.base_url)
    try:
        with pytest.raises(TelegramNetworkError):
            await make_deliver(bot, sessions)(learner.learner_key, "hi")
    finally:
        await bot.session.close()
