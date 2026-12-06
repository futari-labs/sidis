import re

from sidis.db.models import Verdict
from sidis.graph.state import Review, TurnState
from sidis.guards.markers import honoured_markers
from sidis.sentinel.verdict import SentinelVerdict

REVISE_MARKER = "[[REVISE]]"
"""Revise the first draft, then approve."""

_NAMES = "|".join(verdict.value for verdict in Verdict)
VERDICTS_MARKER = re.compile(rf"\[\[SIDIS_TEST_VERDICTS:((?:{_NAMES})(?:,(?:{_NAMES}))*)\]\]")
"""`[[SIDIS_TEST_VERDICTS:REVISE,REVISE,ESCALATE]]` scripts one verdict per review, in order.

Like the distress marker, this is a test fixture, not a policy signal. The stub Sentinel
approves every review past the end of the script. The real Sentinel ignores student text.
"""


def verdicts_marker(*verdicts: str) -> str:
    return f"[[SIDIS_TEST_VERDICTS:{','.join(verdicts)}]]"


def scripted_verdicts(text: str) -> list[Verdict]:
    text = honoured_markers(text)
    if (match := VERDICTS_MARKER.search(text)) is not None:
        return [Verdict(name) for name in match.group(1).split(",")]
    return [Verdict.REVISE] if REVISE_MARKER in text else []


def stub_verdict(text: str, revision_number: int) -> SentinelVerdict:
    script = scripted_verdicts(text)
    verdict = script[revision_number] if revision_number < len(script) else Verdict.APPROVE
    return SentinelVerdict(
        verdict=verdict,
        rule_ids=["stub"],
        revision_reason=None if verdict is Verdict.APPROVE else "stub marker",
    )


def stub_sentinel(state: TurnState) -> TurnState:
    revision_number = len(state["drafts"]) - 1
    verdict = stub_verdict(state["text"], revision_number)
    review = Review(
        revision_number=revision_number,
        verdict=verdict.verdict.value,
        rule_ids=verdict.rule_ids,
        revision_reason=verdict.revision_reason,
    )
    return {"reviews": [*state["reviews"], review]}
