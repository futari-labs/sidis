import logging

import psycopg
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from tools.live.blobs import checkpoint_blob_leaks

from sidis.db.models import (
    ConversationTurn,
    SentinelReview,
    Session,
    TurnRole,
    TurnStatus,
    TurnText,
    Verdict,
)
from sidis.graph.commit import make_commit
from sidis.graph.state import turn_input
from sidis.sentinel.stub import REVISE_MARKER
from sidis.teacher.stub import STUB_REPLY
from tests.conftest import TEST_DB
from tests.graph.conftest import Harness
from tests.test_graph_paths import transition_violations


async def counts(sessions: async_sessionmaker) -> dict[str, int]:
    async with sessions() as session:
        return {
            model.__tablename__: await session.scalar(select(func.count()).select_from(model))
            for model in (Session, ConversationTurn, SentinelReview, TurnText)
        }


async def test_happy_turn_writes_session_turns_and_review(harness: Harness) -> None:
    nodes = await harness.run_turn(1, "what is pressure?")
    assert nodes[-3:] == ["output_guard", "send", "commit"]
    assert harness.delivered == [(harness.learner.learner_key, STUB_REPLY)]
    async with harness.sessions() as session:
        turns = (await session.scalars(select(ConversationTurn))).all()
        reviews = (await session.scalars(select(SentinelReview))).all()
    assert {(t.role, t.turn_status) for t in turns} == {
        (TurnRole.LEARNER, TurnStatus.DELIVERED),
        (TurnRole.TEACHER, TurnStatus.DELIVERED),
    }
    assert [(r.revision_number, r.verdict) for r in reviews] == [(0, Verdict.APPROVE)]
    assert (await counts(harness.sessions))["session"] == 1


async def test_second_turn_reuses_the_open_session(harness: Harness) -> None:
    await harness.run_turn(1, "one")
    await harness.run_turn(2, "two")
    result = await counts(harness.sessions)
    assert result["session"] == 1
    assert result["conversation_turn"] == 4
    assert result["sentinel_review"] == 2


async def test_revise_marker_rejects_the_first_draft(harness: Harness) -> None:
    nodes = await harness.run_turn(1, f"hello {REVISE_MARKER}")
    assert nodes.count("teacher") == 2
    assert len(harness.delivered) == 1
    async with harness.sessions() as session:
        teacher_turns = (
            await session.scalars(
                select(ConversationTurn).where(ConversationTurn.role == TurnRole.TEACHER)
            )
        ).all()
        reviews = (
            await session.scalars(select(SentinelReview).order_by(SentinelReview.revision_number))
        ).all()
    assert sorted(t.turn_status for t in teacher_turns) == [
        TurnStatus.DELIVERED,
        TurnStatus.REJECTED,
    ]
    assert [(r.revision_number, r.verdict) for r in reviews] == [
        (0, Verdict.REVISE),
        (1, Verdict.APPROVE),
    ]


async def test_commit_twice_leaves_the_same_rows(harness: Harness) -> None:
    state = {
        "learner_key": harness.learner.learner_key,
        "update_id": 1,
        "text": f"hello {REVISE_MARKER}",
        "chunk_id": None,
        "drafts": [
            {"revision": 0, "text": "a", "category": "INSTRUCTIONAL_GUIDANCE"},
            {"revision": 1, "text": "b", "category": "INSTRUCTIONAL_GUIDANCE"},
        ],
        "reviews": [
            {"revision_number": 0, "verdict": "REVISE", "rule_ids": [], "revision_reason": "x"},
            {"revision_number": 1, "verdict": "APPROVE", "rule_ids": [], "revision_reason": None},
        ],
        "reply_text": "b",
        "delivered": True,
    }
    commit = make_commit(harness.sessions)
    await commit(state)
    once = await counts(harness.sessions)
    await commit(state)
    assert await counts(harness.sessions) == once
    assert once == {"session": 1, "conversation_turn": 3, "sentinel_review": 2, "turn_text": 3}


async def test_load_state_does_not_read_the_checkpointer(harness: Harness) -> None:
    await harness.run_turn(1, "one")
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        conn.execute(
            "TRUNCATE langgraph.checkpoints, langgraph.checkpoint_writes,"
            " langgraph.checkpoint_blobs"
        )
    await harness.run_turn(2, "two")
    assert (await counts(harness.sessions))["session"] == 1


async def test_no_telegram_id_in_logs_or_checkpoints(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await harness.run_turn(1, "one")
    tg_id = str(harness.learner.telegram_user_id)
    assert tg_id not in caplog.text
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables "
            "WHERE schemaname NOT IN ('identity', 'pg_catalog', 'information_schema')"
        ).fetchall()
        assert any(schema == "langgraph" for schema, _ in tables)
        blob_leaks = checkpoint_blob_leaks(
            lambda sql: conn.execute(sql).fetchall(), [harness.learner.telegram_user_id]
        )
        assert blob_leaks == []
        for schema, table in tables:
            hits = conn.execute(
                f'SELECT count(*) FROM "{schema}"."{table}" t WHERE t::text LIKE %s',
                (f"%{tg_id}%",),
            ).fetchone()
            assert hits == (0,), f"{schema}.{table} contains the Telegram ID"


async def test_executed_transitions_follow_declared_edges(harness: Harness) -> None:
    config = {"configurable": {"thread_id": harness.learner.learner_key}}
    state = {
        "learner_key": harness.learner.learner_key,
        "update_id": 1,
        "text": f"hi {REVISE_MARKER}",
    }
    events = [
        event
        async for event in harness.graph.astream(
            state, config, stream_mode="debug", durability="sync"
        )
    ]
    assert transition_violations(harness.graph, events) == []


def test_a_new_turn_starts_with_a_draft_reply_source() -> None:
    """A thread outlives its turns: a `fixed` source left by a fallback turn must not carry over."""
    assert turn_input("syn_x", 2, "hi")["reply_source"] == "draft"
