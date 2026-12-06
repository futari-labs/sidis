from sidis.db.models import TurnCategory
from sidis.graph.state import Draft, TurnState

STUB_REPLY = "This is a stub teacher reply."


def stub_teacher(state: TurnState) -> TurnState:
    drafts = state["drafts"]
    revision = len(drafts)
    text = STUB_REPLY if revision == 0 else f"{STUB_REPLY} (revision {revision})"
    return {
        "drafts": [
            *drafts,
            Draft(revision=revision, text=text, category=TurnCategory.INSTRUCTIONAL_GUIDANCE.value),
        ]
    }
