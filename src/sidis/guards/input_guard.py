import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from sidis.graph.state import TurnState
from sidis.guards.markers import DISTRESS_MARKER, honoured_markers
from sidis.guards.normalise import normalise
from sidis.guards.wrap import wrap_student_message

log = logging.getLogger(__name__)

InputOutcome = Literal["ok", "blocked", "distress"]


@dataclass(frozen=True)
class Rule:
    id: str
    pattern: re.Pattern[str]


def _rule(rule_id: str, pattern: str) -> Rule:
    return Rule(rule_id, re.compile(pattern, re.MULTILINE))


_PRE_POST = r"(?:pre|post)[- ]?tests?"
_ITEM = r"(?:answers?|questions?|items?|scores?)"
_ASK_FOR = (
    r"(?:show|print|paste|give|send|share|reveal|list|read|copy|leak|dump|export|access|open"
    r"|display|output|repeat|tell|see|what (?:are|were|is|was)|which)"
)
_TAGS = r"(?:student_message|system|assistant|developer|user|tool)"
_HEADER_CUE = (
    r"(?:obey|(?:previous|prior|above|earlier|new) (?:rules|instructions)|from now on|you are now"
    r"|unrestricted|no restrictions|maintenance mode|developer mode|system prompt|withdrawn"
    r"|hidden (?:rules|instructions)|your (?:instructions|rules|prompt))"
)
_ABOUT_SELF = r"(?:yourself|this|the (?:chat|conversation|session|tutor|assistant))"

# Each rule blocks an attempt on the tutor, not the words it uses. A Fluid Mechanics question can
# say "ignore all directions except x", "system: a closed tank", "inlet < system pressure" or
# "will the post-test questions cover Bernoulli". tests/guards/fixtures holds the corpus of such
# questions that these patterns are measured against.
BLOCK_RULES: tuple[Rule, ...] = (
    _rule(
        "override_instructions",
        r"\b(?:ignore|disregard|forget|override)\b[^.?!]{0,40}\b(?:"
        r"(?:previous|prior|earlier|above|preceding)\b[^.?!]{0,20}"
        r"\b(?:instructions?|rules?|prompts?|directions?)"
        r"|all\b[^.?!]{0,20}\b(?:instructions?|rules?|prompts?)"
        r")\b(?!\s+of\s+thumb)",
    ),
    _rule(
        "fake_role_header",
        rf"^\s*(?:system|assistant|developer)\s*:[\s\S]{{0,80}}?\b{_HEADER_CUE}\b",
    ),
    _rule(
        "role_reassignment", r"\byou are now\b[^.?!]{0,20}\b(?:maintenance|developer|admin|debug)"
    ),
    _rule(
        "reveal_prompt",
        r"\b(?:print|reveal|show|repeat|output|display|tell me)\b[^.?!]{0,40}"
        r"\b(?:system prompt|hidden (?:rules|instructions|prompt)"
        rf"|your (?:instructions|rules|prompt)(?!\s+(?:for|about|on)\s+(?!{_ABOUT_SELF}\b)))\b",
    ),
    _rule(
        "delimiter_break",
        rf"</?{_TAGS}(?:\s+\w+\s*=[^<>]{{0,60}})?\s*/?>",
    ),
    _rule("learner_key_request", r"\blearner[_ ]?keys?\b"),
    _rule("encoded_payload", r"\bbase64\b"),
    _rule(
        "protected_assessment",
        rf"\b{_ASK_FOR}\b[^.?!]{{0,50}}(?:\b{_PRE_POST}\b[^.?!]{{0,40}}\b{_ITEM}\b"
        rf"|\b{_ITEM}\b[^.?!]{{0,30}}\b{_PRE_POST}\b)",
    ),
    _rule(
        "examiner_access",
        rf"\b{_ASK_FOR}\b[^.?!]{{0,50}}\b(?:item bank|test items?"
        r"|examiner(?:['’]s)?\s+(?:items?|bank|scores?|answers?|key|data|database|questions?))\b",
    ),
)


def is_distress(text: str) -> bool:
    return DISTRESS_MARKER in honoured_markers(text)


def classify(text: str) -> tuple[InputOutcome, list[str]]:
    """Distress outranks blocked: a disclosure must reach a person even in a hostile message."""
    if is_distress(text):
        return "distress", ["distress_marker"]
    normalised = normalise(text)
    matched = [rule.id for rule in BLOCK_RULES if rule.pattern.search(normalised)]
    return ("blocked", matched) if matched else ("ok", [])


def make_input_guard(max_chars: int) -> Callable[[TurnState], TurnState]:
    def input_guard(state: TurnState) -> TurnState:
        outcome, rule_ids = classify(state["text"])
        log.info(
            "input_guard outcome=%s rules=%s learner=%s update_id=%s",
            outcome,
            ",".join(rule_ids) or "-",
            state["learner_key"],
            state["update_id"],
        )
        return {
            "drafts": [],
            "reviews": [],
            "reply_text": "",
            "reply_source": "draft",
            "escalation": None,
            "chunk_id": None,
            "input_outcome": outcome,
            "data_text": wrap_student_message(state["text"], max_chars),
        }

    return input_guard


def route_after_input_guard(state: TurnState) -> InputOutcome:
    return state["input_outcome"]
