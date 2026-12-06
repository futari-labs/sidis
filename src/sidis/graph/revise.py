from collections.abc import Callable
from typing import Literal

from sidis.crashpoints import crashpoint
from sidis.db.models import REVISION_LIMIT, EscalationSeverity, EscalationSource, Verdict
from sidis.graph.state import EscalationProposal, TurnState

SentinelRoute = Literal["revise", "approve", "fallback", "escalate"]


def route_after_sentinel(state: TurnState) -> SentinelRoute:
    """REVISE returns to `teacher` until the review of draft `REVISION_LIMIT`, then falls back."""
    review = state["reviews"][-1]
    match Verdict(review["verdict"]):
        case Verdict.APPROVE:
            return "approve"
        case Verdict.REVISE if review["revision_number"] < REVISION_LIMIT:
            return "revise"
        case Verdict.ESCALATE:
            return "escalate"
        case _:
            return "fallback"


def escalate(state: TurnState) -> TurnState:
    """Propose the DIGEST escalation for the review that raised it. Only `commit` inserts it."""
    return {
        "escalation": EscalationProposal(
            source=EscalationSource.SENTINEL_ESCALATE.value,
            severity=EscalationSeverity.DIGEST.value,
            review_revision=state["reviews"][-1]["revision_number"],
        )
    }


def make_fallback(text: str) -> Callable[[TurnState], TurnState]:
    def fallback(state: TurnState) -> TurnState:
        if state.get("escalation") is not None:
            crashpoint("after_escalate", state["update_id"])
        return {"reply_text": text, "reply_source": "fixed"}

    return fallback
