from typing import Literal, NotRequired, TypedDict


class Draft(TypedDict):
    revision: int
    text: str
    category: str
    """The Teacher's own label, a `TurnCategory` value. `commit` writes it as given."""


class Review(TypedDict):
    revision_number: int
    verdict: str
    rule_ids: list[str]
    revision_reason: str | None


class EscalationProposal(TypedDict):
    """An agent node's request for an EscalationItem. Only `commit` inserts it."""

    source: str
    severity: str
    review_revision: NotRequired[int]
    """The `revision_number` of the review that raised it. Absent for a distress alert."""


class TurnState(TypedDict, total=False):
    learner_key: str
    update_id: int
    text: str
    input_outcome: Literal["ok", "blocked", "distress"] | None
    data_text: str
    chunk_id: str | None
    competence_status: str
    competence_level: int | None
    drafts: list[Draft]
    reviews: list[Review]
    escalation: EscalationProposal | None
    reply_text: str
    reply_source: Literal["draft", "fixed"]
    """`fixed` when `reply_text` is a safe reply or the fallback, not a draft."""
    delivered: bool


def turn_input(learner_key: str, update_id: int, text: str) -> TurnState:
    """The graph input for a new turn. The checkpoint thread outlives the turn, so every per-turn
    field is written here: a field left out would keep the previous turn's value until a node
    overwrote it, and an abandoned turn would inherit that turn's escalation.
    """
    return {
        "learner_key": learner_key,
        "update_id": update_id,
        "text": text,
        "input_outcome": None,
        "data_text": "",
        "chunk_id": None,
        "drafts": [],
        "reviews": [],
        "escalation": None,
        "reply_text": "",
        "reply_source": "draft",
        "delivered": False,
    }
