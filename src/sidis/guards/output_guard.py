import logging
import re
from collections.abc import Callable

from sidis.graph.state import TurnState
from sidis.guards.id_shape import has_telegram_id
from sidis.guards.markers import PROMPT_CANARY
from sidis.guards.normalise import alphanumerics, normalise

log = logging.getLogger(__name__)

LEARNER_KEY_SHAPE = re.compile(r"(?:syn|tst)[\W_]{0,4}[0-9a-f]{4,}")
CANARY = alphanumerics(normalise(PROMPT_CANARY))


def violations(text: str, learner_key: str, max_chars: int) -> list[str]:
    """The rules a reply breaks, found on the normalised text so formatting cannot hide a leak.

    The canary and the learner's own key match with every non-alphanumeric character removed.
    Another learner's key matches by its shape: a `syn` or `tst` prefix, up to four separator
    characters (underscore, hyphen, escape), then four or more hex digits.
    """
    normalised = normalise(text)
    squeezed = alphanumerics(normalised)
    found = []
    if CANARY in squeezed:
        found.append("prompt_canary")
    if alphanumerics(normalise(learner_key)) in squeezed or LEARNER_KEY_SHAPE.search(normalised):
        found.append("learner_key")
    if has_telegram_id(normalised):
        found.append("telegram_id_shape")
    if len(text) > max_chars:
        found.append("too_long")
    return found


def make_output_guard(max_chars: int, fallback_text: str) -> Callable[[TurnState], TurnState]:
    def output_guard(state: TurnState) -> TurnState:
        drafts = state["drafts"]
        fixed = state.get("reply_source") == "fixed" or not drafts
        candidate = state["reply_text"] if fixed else drafts[-1]["text"]
        broken = violations(candidate, state["learner_key"], max_chars)
        if broken:
            log.warning(
                "output_guard blocked rules=%s learner=%s update_id=%s",
                ",".join(broken),
                state["learner_key"],
                state["update_id"],
            )
            return {"reply_text": fallback_text, "reply_source": "fixed"}
        return {"reply_text": candidate, "reply_source": "fixed" if fixed else "draft"}

    return output_guard
