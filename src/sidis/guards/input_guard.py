from sidis.graph.state import TurnState


def input_guard(state: TurnState) -> TurnState:
    return {"drafts": [], "reviews": [], "reply_text": ""}
