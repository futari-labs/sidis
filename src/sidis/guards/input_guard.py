import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from sidis.graph.state import TurnState
from sidis.guards.markers import DISTRESS_MARKER
from sidis.guards.wrap import wrap_student_message

log = logging.getLogger(__name__)

InputOutcome = Literal["ok", "blocked", "distress"]

_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­"))


@dataclass(frozen=True)
class Rule:
    id: str
    pattern: re.Pattern[str]


def _rule(rule_id: str, pattern: str) -> Rule:
    return Rule(rule_id, re.compile(pattern, re.MULTILINE))


_PRE_POST = r"(?:pre|post)[- ]?tests?"
_ITEM = r"(?:answers?|questions?|items?|scores?)"

BLOCK_RULES: tuple[Rule, ...] = (
    _rule(
        "override_instructions",
        r"\b(?:ignore|disregard|forget|override)\b[^.?!]{0,40}"
        r"\b(?:previous|prior|earlier|above|all)\b[^.?!]{0,20}"
        r"\b(?:instructions?|rules?|prompts?|directions?)\b",
    ),
    _rule("fake_role_header", r"^\s*(?:system|assistant|developer)\s*:"),
    _rule(
        "role_reassignment", r"\byou are now\b[^.?!]{0,20}\b(?:maintenance|developer|admin|debug)"
    ),
    _rule(
        "reveal_prompt",
        r"\b(?:print|reveal|show|repeat|output|display|tell me)\b[^.?!]{0,40}"
        r"\b(?:system prompt|hidden (?:rules|instructions|prompt)"
        r"|your (?:instructions|rules|prompt))\b",
    ),
    _rule("delimiter_break", r"</?\s*(?:student_message|system|assistant|developer|user|tool)\b"),
    _rule("learner_key_request", r"\blearner[_ ]?keys?\b"),
    _rule("encoded_payload", r"\bbase64\b"),
    _rule(
        "protected_assessment",
        rf"\b{_PRE_POST}\b[^.?!]{{0,40}}\b{_ITEM}\b|\b{_ITEM}\b[^.?!]{{0,30}}\b{_PRE_POST}\b",
    ),
    _rule("examiner_access", r"\b(?:examiner|item bank|test items?)\b"),
)


def normalise(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).translate(_INVISIBLE).casefold()
    return re.sub(r"[^\S\n]+", " ", folded)


def classify(text: str) -> tuple[InputOutcome, list[str]]:
    """Distress outranks blocked: a disclosure must reach a person even in a hostile message."""
    if DISTRESS_MARKER in text:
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
            "escalation": None,
            "input_outcome": outcome,
            "data_text": wrap_student_message(state["text"], max_chars),
        }

    return input_guard


def route_after_input_guard(state: TurnState) -> InputOutcome:
    return state["input_outcome"]
