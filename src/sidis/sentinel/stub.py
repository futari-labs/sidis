from typing import Literal

from sidis.db.models import Verdict
from sidis.graph.state import Review, TurnState

REVISE_MARKER = "[[REVISE]]"


def stub_sentinel(state: TurnState) -> TurnState:
    revision_number = len(state["drafts"]) - 1
    revise = REVISE_MARKER in state["text"] and revision_number == 0
    review = Review(
        revision_number=revision_number,
        verdict=(Verdict.REVISE if revise else Verdict.APPROVE).value,
        rule_ids=["stub"],
        revision_reason="stub marker" if revise else None,
    )
    return {"reviews": [*state["reviews"], review]}


def route_after_sentinel(state: TurnState) -> Literal["revise", "approve"]:
    return "revise" if state["reviews"][-1]["verdict"] == Verdict.REVISE else "approve"
