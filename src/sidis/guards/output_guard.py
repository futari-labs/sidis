import logging
import re
from collections.abc import Callable

from sidis.graph.state import TurnState
from sidis.guards.markers import PROMPT_CANARY

log = logging.getLogger(__name__)

LEARNER_KEY_SHAPE = re.compile(r"\b(?:syn|tst)_[0-9A-Za-z]+")
TELEGRAM_ID_SHAPE = re.compile(r"(?<!\d)\d{9,}(?!\d)")


def violations(text: str, learner_key: str, max_chars: int) -> list[str]:
    """The rules a reply breaks. Telegram IDs are 9 or more digits, so any such run is blocked."""
    found = []
    if PROMPT_CANARY in text:
        found.append("prompt_canary")
    if learner_key in text or LEARNER_KEY_SHAPE.search(text):
        found.append("learner_key")
    if TELEGRAM_ID_SHAPE.search(text):
        found.append("telegram_id_shape")
    if len(text) > max_chars:
        found.append("too_long")
    return found


def make_output_guard(max_chars: int, fallback_text: str) -> Callable[[TurnState], TurnState]:
    def output_guard(state: TurnState) -> TurnState:
        drafts = state["drafts"]
        candidate = drafts[-1]["text"] if drafts else state["reply_text"]
        broken = violations(candidate, state["learner_key"], max_chars)
        if broken:
            log.warning(
                "output_guard blocked rules=%s learner=%s update_id=%s",
                ",".join(broken),
                state["learner_key"],
                state["update_id"],
            )
            return {"reply_text": fallback_text}
        return {"reply_text": candidate}

    return output_guard
