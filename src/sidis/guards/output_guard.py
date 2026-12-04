from collections.abc import Callable

from sidis.graph.state import TurnState


def make_output_guard(max_chars: int) -> Callable[[TurnState], TurnState]:
    def output_guard(state: TurnState) -> TurnState:
        return {"reply_text": state["drafts"][-1]["text"][:max_chars]}

    return output_guard
