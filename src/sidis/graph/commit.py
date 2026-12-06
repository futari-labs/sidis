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
    NONINSTRUCTIONAL_CATEGORIES,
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
    category: TurnCategory = TurnCategory.TECHNICAL,
) -> dict[str, Any]:
    """Only a delivered, instructional turn is pedagogically relevant (schema.md section 6)."""
    return {
        "turn_id": turn_id,
        "session_id": session_id,
        "chunk_id": chunk_id,
        "role": role,
        "turn_status": status,
        "turn_category": category,
        "pedagogically_relevant": status is TurnStatus.DELIVERED
        and category not in NONINSTRUCTIONAL_CATEGORIES,
        "content_ref": f"raw.turn_text/{turn_id}",
    }


def make_commit(
    sessions: async_sessionmaker,
) -> Callable[[TurnState], Awaitable[TurnState]]:
    async def commit(state: TurnState) -> TurnState:
        learner_key, update_id = state["learner_key"], state["update_id"]
        drafts, reviews = state["drafts"], state["reviews"]
        chunk_id = state.get("chunk_id")
        fixed_reply = state.get("reply_source") == "fixed" or not drafts
        sent = TurnStatus.DELIVERED if state.get("delivered", False) else TurnStatus.UNDELIVERED
        turns: list[dict[str, Any]] = []
        texts: list[dict[str, Any]] = []
        async with sessions.begin() as session:
            session_id = await _open_session(session, learner_key, update_id)
            learner_turn = keys.turn_id(learner_key, update_id, TurnRole.LEARNER, 0)
            turns.append(
                _turn_row(
                    learner_turn, session_id, chunk_id, TurnRole.LEARNER, TurnStatus.DELIVERED
                )
            )
            texts.append({"turn_id": learner_turn, "body": state["text"]})
            draft_turns: dict[int, uuid.UUID] = {}
            for draft in drafts:
                revision = draft["revision"]
                draft_turns[revision] = keys.turn_id(
                    learner_key, update_id, TurnRole.TEACHER, revision
                )
                is_reply = not fixed_reply and draft is drafts[-1]
                status = sent if is_reply else TurnStatus.REJECTED
                turns.append(
                    _turn_row(
                        draft_turns[revision],
                        session_id,
                        chunk_id,
                        TurnRole.TEACHER,
                        status,
                        TurnCategory.INSTRUCTIONAL_GUIDANCE,
                    )
                )
                texts.append(
                    {
                        "turn_id": draft_turns[revision],
                        "body": state["reply_text"] if is_reply else draft["text"],
                    }
                )
            if fixed_reply:
                system_turn = keys.turn_id(learner_key, update_id, TurnRole.SYSTEM, 0)
                turns.append(_turn_row(system_turn, session_id, chunk_id, TurnRole.SYSTEM, sent))
                texts.append({"turn_id": system_turn, "body": state["reply_text"]})
            await session.execute(insert(ConversationTurn).on_conflict_do_nothing(), turns)
            await session.execute(text(f"SET LOCAL ROLE {RAW_ROLE}"))
            await session.execute(insert(TurnText).on_conflict_do_nothing(), texts)
            await session.execute(text("RESET ROLE"))
            if reviews:
                await session.execute(
                    insert(SentinelReview).on_conflict_do_nothing(),
                    [
                        {
                            "review_id": keys.review_id(
                                learner_key, update_id, r["revision_number"]
                            ),
                            "proposed_turn_id": draft_turns[r["revision_number"]],
                            "revision_number": r["revision_number"],
                            "verdict": r["verdict"],
                            "rule_ids_json": r["rule_ids"],
                            "evidence_refs_json": [],
                            "revision_reason": r["revision_reason"],
                        }
                        for r in reviews
                    ],
                )
            if (proposal := state.get("escalation")) is not None:
                revision = proposal.get("review_revision")
                await session.execute(
                    insert(EscalationItem).on_conflict_do_nothing(),
                    {
                        "escalation_id": keys.escalation_id(
                            learner_key, update_id, proposal["source"]
                        ),
                        "learner_key": learner_key,
                        "session_id": session_id,
                        "source_turn_id": learner_turn,
                        "review_id": (
                            None
                            if revision is None
                            else keys.review_id(learner_key, update_id, revision)
                        ),
                        "source": EscalationSource(proposal["source"]),
                        "severity": EscalationSeverity(proposal["severity"]),
                        "status": EscalationStatus.OPEN,
                    },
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
