from typing import Literal, TypedDict


class Draft(TypedDict):
    revision: int
    text: str


class Review(TypedDict):
    revision_number: int
    verdict: str
    rule_ids: list[str]
    revision_reason: str | None


class EscalationProposal(TypedDict):
    """An agent node's request for an EscalationItem. Only `commit` inserts it."""

    source: str
    severity: str


class TurnState(TypedDict, total=False):
    learner_key: str
    update_id: int
    text: str
    input_outcome: Literal["ok", "blocked", "distress"]
    data_text: str
    chunk_id: str | None
    competence_status: str
    competence_level: int | None
    drafts: list[Draft]
    reviews: list[Review]
    escalation: EscalationProposal | None
    reply_text: str
    delivered: bool
