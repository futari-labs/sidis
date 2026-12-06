import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sidis.db import keys
from sidis.db.engine import make_sessions
from sidis.db.models import (
    ConversationTurn,
    EscalationItem,
    EscalationSeverity,
    EscalationSource,
    EscalationStatus,
    SentinelReview,
    Session,
    TurnCategory,
    TurnRole,
    TurnStatus,
    TurnText,
)
from sidis.db.session import RAW_ROLE, Role, commit_engine, verify_role
from sidis.graph.deps import CommitNode
from sidis.graph.state import TurnState


async def _open_session(session: AsyncSession, learner_key: str, update_id: int) -> uuid.UUID:
    open_session = select(Session.session_id).where(
        Session.learner_key == learner_key, Session.ended_at.is_(None)
    )
    existing = await session.scalar(open_session)
    if existing is not None:
        return existing
    await session.execute(
        insert(Session)
        .values(session_id=keys.session_id(learner_key, update_id), learner_key=learner_key)
        .on_conflict_do_nothing()
    )
    return await session.scalar(open_session)


def _turn_row(
    turn_id: uuid.UUID,
    session_id: uuid.UUID,
    chunk_id: str | None,
    role: TurnRole,
    status: TurnStatus,
) -> dict[str, Any]:
    return {
        "turn_id": turn_id,
        "session_id": session_id,
        "chunk_id": chunk_id,
        "role": role,
        "turn_status": status,
        "turn_category": TurnCategory.TECHNICAL,
        "pedagogically_relevant": False,
        "content_ref": f"raw.turn_text/{turn_id}",
    }


def make_commit(
    sessions: async_sessionmaker,
) -> Callable[[TurnState], Awaitable[TurnState]]:
    async def commit(state: TurnState) -> TurnState:
        learner_key, update_id = state["learner_key"], state["update_id"]
        reviews = state["reviews"]
        replies = [(d["revision"], d["text"]) for d in state["drafts"]] or [(0, "")]
        final = replies[-1][0]
        chunk_id = state.get("chunk_id")
        reply_role = (
            TurnRole.TEACHER if state.get("input_outcome", "ok") == "ok" else TurnRole.SYSTEM
        )
        turns: list[dict[str, Any]] = []
        texts: list[dict[str, Any]] = []
        async with sessions.begin() as session:
            session_id = await _open_session(session, learner_key, update_id)
            learner_turn = keys.turn_id(learner_key, update_id, TurnRole.LEARNER, 0)
            turns.append(
                _turn_row(
                    learner_turn,
                    session_id,
                    chunk_id,
                    TurnRole.LEARNER,
                    TurnStatus.DELIVERED,
                )
            )
            texts.append({"turn_id": learner_turn, "body": state["text"]})
            teacher_turns: dict[int, uuid.UUID] = {}
            for revision, draft_text in replies:
                is_final = revision == final
                teacher_turn = keys.turn_id(learner_key, update_id, reply_role, revision)
                teacher_turns[revision] = teacher_turn
                status = TurnStatus.REJECTED
                if is_final:
                    delivered = state.get("delivered", False)
                    status = TurnStatus.DELIVERED if delivered else TurnStatus.UNDELIVERED
                turns.append(_turn_row(teacher_turn, session_id, chunk_id, reply_role, status))
                body = state["reply_text"] if is_final else draft_text
                texts.append({"turn_id": teacher_turn, "body": body})
            await session.execute(insert(ConversationTurn).on_conflict_do_nothing(), turns)
            await session.execute(text(f"SET LOCAL ROLE {RAW_ROLE}"))
            await session.execute(insert(TurnText).on_conflict_do_nothing(), texts)
            await session.execute(text("RESET ROLE"))
            if (proposal := state.get("escalation")) is not None:
                await session.execute(
                    insert(EscalationItem).on_conflict_do_nothing(),
                    {
                        "escalation_id": keys.escalation_id(
                            learner_key, update_id, proposal["source"]
                        ),
                        "learner_key": learner_key,
                        "session_id": session_id,
                        "source_turn_id": learner_turn,
                        "source": EscalationSource(proposal["source"]),
                        "severity": EscalationSeverity(proposal["severity"]),
                        "status": EscalationStatus.OPEN,
                    },
                )
            if reviews:
                await session.execute(
                    insert(SentinelReview).on_conflict_do_nothing(),
                    [
                        {
                            "review_id": keys.review_id(
                                learner_key, update_id, r["revision_number"]
                            ),
                            "proposed_turn_id": teacher_turns[r["revision_number"]],
                            "revision_number": r["revision_number"],
                            "verdict": r["verdict"],
                            "rule_ids_json": r["rule_ids"],
                            "evidence_refs_json": [],
                            "revision_reason": r["revision_reason"],
                        }
                        for r in reviews
                    ],
                )
        return {}

    return commit


@asynccontextmanager
async def open_commit(
    database_url: str,
) -> AsyncIterator[CommitNode]:
    """The commit node on its own `sidis_commit` engine, the only one in the program."""
    engine = commit_engine(database_url)
    try:
        await verify_role(engine, Role.COMMIT)
        yield make_commit(make_sessions(engine))
    finally:
        await engine.dispose()
