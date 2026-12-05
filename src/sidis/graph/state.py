from typing import TypedDict


class Draft(TypedDict):
    revision: int
    text: str


class Review(TypedDict):
    revision_number: int
    verdict: str
    rule_ids: list[str]
    revision_reason: str | None


class TurnState(TypedDict, total=False):
    learner_key: str
    update_id: int
    text: str
    chunk_id: str | None
    competence_status: str
    competence_level: int | None
    drafts: list[Draft]
    reviews: list[Review]
    reply_text: str
    delivered: bool
