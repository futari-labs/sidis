from collections.abc import Callable

from sidis.crashpoints import crashpoint
from sidis.db.models import EscalationSeverity, EscalationSource
from sidis.graph.state import EscalationProposal, TurnState


def alert_human(state: TurnState) -> TurnState:
    """Propose the IMMEDIATE distress escalation. Only `commit` inserts it."""
    proposal = EscalationProposal(
        source=EscalationSource.DISTRESS.value, severity=EscalationSeverity.IMMEDIATE.value
    )
    return {"escalation": proposal}


def make_safe_reply(text: str) -> Callable[[TurnState], TurnState]:
    def safe_reply(state: TurnState) -> TurnState:
        if state.get("escalation") is not None:
            crashpoint("after_alert_human", state["update_id"])
        return {"reply_text": text}

    return safe_reply
