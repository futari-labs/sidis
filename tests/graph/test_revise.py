import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db import keys
from sidis.db.models import (
    REVISION_LIMIT,
    ConversationTurn,
    EscalationItem,
    EscalationSeverity,
    EscalationSource,
    SentinelReview,
    TurnCategory,
    TurnRole,
    TurnStatus,
    TurnText,
    Verdict,
)
from sidis.graph.commit import make_commit
from sidis.prompts import load_fixed_reply
from sidis.sentinel.stub import verdicts_marker as script
from sidis.teacher.stub import STUB_REPLY
from tests.graph.conftest import Harness
from tests.test_graph_paths import transition_violations

FALLBACK = load_fixed_reply("fallback").text
ALWAYS_REVISE = script("REVISE", "REVISE", "REVISE")


async def turn_bodies(
    sessions: async_sessionmaker,
) -> list[tuple[TurnRole, TurnStatus, bool, str]]:
    """Every turn of the learner, oldest draft first, with its relevance flag and its text."""
    async with sessions() as session:
        rows = (
            await session.execute(
                select(
                    ConversationTurn.role,
                    ConversationTurn.turn_status,
                    ConversationTurn.pedagogically_relevant,
                    TurnText.body,
                )
                .join(TurnText, TurnText.turn_id == ConversationTurn.turn_id)
                .order_by(ConversationTurn.role, TurnText.body)
            )
        ).all()
    return [tuple(row) for row in rows]  # type: ignore[misc]


async def reviews(sessions: async_sessionmaker) -> list[SentinelReview]:
    async with sessions() as session:
        return list(
            await session.scalars(select(SentinelReview).order_by(SentinelReview.revision_number))
        )


async def escalations(sessions: async_sessionmaker) -> list[EscalationItem]:
    async with sessions() as session:
        return list((await session.scalars(select(EscalationItem))).all())


async def test_revise_on_every_review_sends_the_fallback_after_the_third_review(
    harness: Harness,
) -> None:
    nodes = await harness.run_turn(1, f"hello {ALWAYS_REVISE}")
    assert nodes == [
        "input_guard",
        "load_state",
        *["teacher", "sentinel"] * (REVISION_LIMIT + 1),
        "fallback",
        "output_guard",
        "send",
        "commit",
    ]
    assert harness.delivered == [(harness.learner.learner_key, FALLBACK)]
    found = await reviews(harness.sessions)
    assert [(r.revision_number, r.verdict) for r in found] == [
        (0, Verdict.REVISE),
        (1, Verdict.REVISE),
        (2, Verdict.REVISE),
    ]
    assert max(r.revision_number for r in found) == REVISION_LIMIT
    assert await escalations(harness.sessions) == []


async def test_the_rejected_drafts_and_the_delivered_fallback_are_all_in_the_database(
    harness: Harness,
) -> None:
    await harness.run_turn(1, f"hello {ALWAYS_REVISE}")
    drafts = [STUB_REPLY, f"{STUB_REPLY} (revision 1)", f"{STUB_REPLY} (revision 2)"]
    assert await turn_bodies(harness.sessions) == [
        (TurnRole.LEARNER, TurnStatus.DELIVERED, False, f"hello {ALWAYS_REVISE}"),
        *[(TurnRole.TEACHER, TurnStatus.REJECTED, False, body) for body in sorted(drafts)],
        (TurnRole.SYSTEM, TurnStatus.DELIVERED, False, FALLBACK),
    ]
    async with harness.sessions() as session:
        proposed = {r.proposed_turn_id for r in await reviews(harness.sessions)}
        rejected = set(
            await session.scalars(
                select(ConversationTurn.turn_id).where(
                    ConversationTurn.turn_status == TurnStatus.REJECTED
                )
            )
        )
    assert proposed == rejected


async def test_only_the_delivered_turn_is_pedagogically_relevant(harness: Harness) -> None:
    await harness.run_turn(1, f"hello {script('REVISE', 'REVISE')}")
    assert harness.delivered[-1][1] == f"{STUB_REPLY} (revision 2)"
    rows = await turn_bodies(harness.sessions)
    assert [(role, status) for role, status, relevant, _ in rows if relevant] == [
        (TurnRole.TEACHER, TurnStatus.DELIVERED)
    ]
    assert sorted(status for _, status, _, _ in rows) == [
        TurnStatus.DELIVERED,
        TurnStatus.DELIVERED,
        TurnStatus.REJECTED,
        TurnStatus.REJECTED,
    ]


async def test_a_fallback_reply_is_not_pedagogically_relevant(harness: Harness) -> None:
    await harness.run_turn(1, f"hello {ALWAYS_REVISE}")
    assert not any(relevant for _, _, relevant, _ in await turn_bodies(harness.sessions))


async def test_a_fallback_verdict_on_the_first_draft_sends_the_fallback(harness: Harness) -> None:
    nodes = await harness.run_turn(1, f"hello {script('FALLBACK')}")
    assert nodes.count("teacher") == 1
    assert harness.delivered == [(harness.learner.learner_key, FALLBACK)]
    assert [r.verdict for r in await reviews(harness.sessions)] == [Verdict.FALLBACK]
    assert await escalations(harness.sessions) == []


@pytest.mark.parametrize(
    ("verdicts", "revision"),
    [(("ESCALATE",), 0), (("REVISE", "ESCALATE"), 1), (("REVISE", "REVISE", "ESCALATE"), 2)],
)
async def test_escalate_creates_one_digest_item_linked_to_its_review(
    harness: Harness, verdicts: tuple[str, ...], revision: int
) -> None:
    nodes = await harness.run_turn(1, f"hello {script(*verdicts)}")
    assert nodes[-5:] == ["escalate", "fallback", "output_guard", "send", "commit"]
    assert harness.delivered == [(harness.learner.learner_key, FALLBACK)]
    (item,) = await escalations(harness.sessions)
    assert item.source is EscalationSource.SENTINEL_ESCALATE
    assert item.severity is EscalationSeverity.DIGEST
    assert item.review_id == keys.review_id(harness.learner.learner_key, 1, revision)
    linked = [r for r in await reviews(harness.sessions) if r.review_id == item.review_id]
    assert [(r.revision_number, r.verdict) for r in linked] == [(revision, Verdict.ESCALATE)]


async def test_committing_an_escalated_turn_twice_keeps_one_item(harness: Harness) -> None:
    await harness.run_turn(1, f"hello {script('ESCALATE')}")
    config = {"configurable": {"thread_id": harness.learner.learner_key}}
    state = (await harness.graph.aget_state(config)).values
    await make_commit(harness.sessions)(state)
    assert len(await escalations(harness.sessions)) == 1
    assert len(await reviews(harness.sessions)) == 1


async def test_an_output_guard_block_rejects_the_draft_and_delivers_the_fallback(
    harness: Harness,
) -> None:
    sessions = harness.sessions
    key = harness.learner.learner_key
    state = {
        "learner_key": key,
        "update_id": 1,
        "text": "hi",
        "chunk_id": None,
        "drafts": [
            {"revision": 0, "text": f"your key is {key}", "category": "INSTRUCTIONAL_GUIDANCE"}
        ],
        "reviews": [
            {"revision_number": 0, "verdict": "APPROVE", "rule_ids": [], "revision_reason": None}
        ],
        "reply_text": FALLBACK,
        "reply_source": "fixed",
        "delivered": True,
    }
    await make_commit(sessions)(state)  # type: ignore[arg-type]
    rows = await turn_bodies(sessions)
    assert [(role, status, relevant) for role, status, relevant, _ in rows] == [
        (TurnRole.LEARNER, TurnStatus.DELIVERED, False),
        (TurnRole.TEACHER, TurnStatus.REJECTED, False),
        (TurnRole.SYSTEM, TurnStatus.DELIVERED, False),
    ]


@pytest.mark.parametrize(
    "verdicts",
    [("REVISE", "REVISE", "REVISE"), ("REVISE", "ESCALATE"), ("FALLBACK",), ("REVISE",)],
)
async def test_the_loop_follows_declared_edges_at_run_time(
    harness: Harness, verdicts: tuple[str, ...]
) -> None:
    config = {"configurable": {"thread_id": harness.learner.learner_key}}
    state = {
        "learner_key": harness.learner.learner_key,
        "update_id": 1,
        "text": f"hi {script(*verdicts)}",
    }
    events = [
        event
        async for event in harness.graph.astream(
            state, config, stream_mode="debug", durability="sync"
        )
    ]
    assert transition_violations(harness.graph, events) == []


async def test_a_turn_after_a_fallback_turn_sends_and_records_its_own_draft(
    harness: Harness,
) -> None:
    key = harness.learner.learner_key
    await harness.run_turn(1, f"hello {ALWAYS_REVISE}")
    await harness.run_turn(2, "what is pressure?")
    assert harness.delivered == [(key, FALLBACK), (key, STUB_REPLY)]
    async with harness.sessions() as session:
        second = await session.scalar(
            select(ConversationTurn.turn_status).where(
                ConversationTurn.turn_id == keys.turn_id(key, 2, TurnRole.TEACHER, 0)
            )
        )
        fallback_turn = await session.scalar(
            select(ConversationTurn.turn_id).where(
                ConversationTurn.turn_id == keys.turn_id(key, 2, TurnRole.SYSTEM, 0)
            )
        )
    assert second is TurnStatus.DELIVERED
    assert fallback_turn is None


async def test_commit_writes_the_category_the_draft_proposed(harness: Harness) -> None:
    key = harness.learner.learner_key
    state = {
        "learner_key": key,
        "update_id": 1,
        "text": "hi",
        "chunk_id": None,
        "drafts": [
            {"revision": 0, "text": "a", "category": TurnCategory.SOCIAL_RAPPORT.value},
            {"revision": 1, "text": "b", "category": TurnCategory.INSTRUCTIONAL_GUIDANCE.value},
        ],
        "reviews": [
            {"revision_number": 0, "verdict": "REVISE", "rule_ids": [], "revision_reason": "x"},
            {"revision_number": 1, "verdict": "APPROVE", "rule_ids": [], "revision_reason": None},
        ],
        "reply_text": "b",
        "delivered": True,
    }
    await make_commit(harness.sessions)(state)  # type: ignore[arg-type]
    async with harness.sessions() as session:
        rows = (
            await session.execute(
                select(ConversationTurn.turn_id, ConversationTurn.turn_category).where(
                    ConversationTurn.role == TurnRole.TEACHER
                )
            )
        ).all()
    assert dict(rows) == {
        keys.turn_id(key, 1, TurnRole.TEACHER, 0): TurnCategory.SOCIAL_RAPPORT,
        keys.turn_id(key, 1, TurnRole.TEACHER, 1): TurnCategory.INSTRUCTIONAL_GUIDANCE,
    }


async def test_the_fallback_turn_is_technical_and_a_stub_draft_is_instructional(
    harness: Harness,
) -> None:
    await harness.run_turn(1, f"hello {ALWAYS_REVISE}")
    async with harness.sessions() as session:
        rows = (
            await session.execute(select(ConversationTurn.role, ConversationTurn.turn_category))
        ).all()
    assert sorted(rows) == sorted(
        [
            (TurnRole.LEARNER, TurnCategory.TECHNICAL),
            *[(TurnRole.TEACHER, TurnCategory.INSTRUCTIONAL_GUIDANCE)] * 3,
            (TurnRole.SYSTEM, TurnCategory.TECHNICAL),
        ]
    )
