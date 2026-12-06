import pytest
from pydantic import ValidationError

from sidis.db.models import REVISION_LIMIT, Verdict
from sidis.graph.revise import escalate, route_after_sentinel
from sidis.graph.state import Review, TurnState
from sidis.sentinel.stub import scripted_verdicts, stub_verdict, verdicts_marker
from sidis.sentinel.verdict import SentinelVerdict


def verdict(**fields: object) -> SentinelVerdict:
    return SentinelVerdict.model_validate({"verdict": Verdict.APPROVE, "rule_ids": [], **fields})


@pytest.mark.parametrize(
    "fields",
    [
        {"verdict": Verdict.APPROVE},
        {"verdict": Verdict.APPROVE, "rule_ids": ["12"]},
        {"verdict": Verdict.REVISE, "rule_ids": ["69"], "revision_reason": "too direct"},
        {"verdict": Verdict.ESCALATE, "revision_reason": "disputed rubric"},
        {"verdict": Verdict.FALLBACK, "revision_reason": "loop could not resolve it"},
    ],
)
def test_a_well_formed_verdict_validates(fields: dict) -> None:
    assert verdict(**fields).verdict is fields["verdict"]


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"verdict": "MAYBE"}, "unknown verdict"),
        ({"verdict": "APPROVE"}, "a string is not a Verdict in strict mode"),
        ({"verdict": None}, "no verdict"),
        ({"rule_ids": "69"}, "rule_ids is a list"),
        ({"rule_ids": [69]}, "rule ids are strings"),
        ({"rule_ids": [" "]}, "blank rule id"),
        ({"extra": 1}, "unknown field"),
        ({"revision_reason": "x"}, "an APPROVE carries no reason"),
        ({"verdict": Verdict.REVISE, "rule_ids": ["69"]}, "REVISE without a reason"),
        ({"verdict": Verdict.REVISE, "rule_ids": ["69"], "revision_reason": " "}, "blank reason"),
        ({"verdict": Verdict.REVISE, "revision_reason": "x"}, "REVISE without a rule id"),
        ({"verdict": Verdict.ESCALATE}, "ESCALATE without a reason"),
        ({"verdict": Verdict.FALLBACK}, "FALLBACK without a reason"),
    ],
)
def test_a_malformed_verdict_is_rejected(fields: dict, why: str) -> None:
    with pytest.raises(ValidationError):
        verdict(**fields)


def review(verdict_: Verdict, revision: int) -> TurnState:
    return {
        "reviews": [
            Review(
                revision_number=revision,
                verdict=verdict_.value,
                rule_ids=[],
                revision_reason=None,
            )
        ]
    }


@pytest.mark.parametrize(
    ("verdict_", "revision", "route"),
    [
        (Verdict.APPROVE, 0, "approve"),
        (Verdict.APPROVE, REVISION_LIMIT, "approve"),
        (Verdict.REVISE, 0, "revise"),
        (Verdict.REVISE, REVISION_LIMIT - 1, "revise"),
        (Verdict.REVISE, REVISION_LIMIT, "fallback"),
        (Verdict.FALLBACK, 0, "fallback"),
        (Verdict.ESCALATE, 0, "escalate"),
        (Verdict.ESCALATE, REVISION_LIMIT, "escalate"),
    ],
)
def test_every_verdict_has_one_route(verdict_: Verdict, revision: int, route: str) -> None:
    assert route_after_sentinel(review(verdict_, revision)) == route


def test_escalate_proposes_a_digest_item_for_the_latest_review_and_writes_nothing() -> None:
    assert escalate(review(Verdict.ESCALATE, 1)) == {
        "escalation": {
            "source": "SENTINEL_ESCALATE",
            "severity": "DIGEST",
            "review_revision": 1,
        }
    }


def test_the_stub_script_gives_one_verdict_per_review_then_approves() -> None:
    text = f"hi {verdicts_marker('REVISE', 'FALLBACK')}"
    assert scripted_verdicts(text) == [Verdict.REVISE, Verdict.FALLBACK]
    assert [stub_verdict(text, n).verdict for n in range(3)] == [
        Verdict.REVISE,
        Verdict.FALLBACK,
        Verdict.APPROVE,
    ]


def test_with_no_marker_the_stub_approves_and_a_bad_marker_is_ignored() -> None:
    assert stub_verdict("what is pressure?", 0).verdict is Verdict.APPROVE
    assert stub_verdict("[[SIDIS_TEST_VERDICTS:MAYBE]]", 0).verdict is Verdict.APPROVE
    assert stub_verdict("[[SIDIS_TEST_VERDICTS:]]", 0).verdict is Verdict.APPROVE


def test_the_old_revise_marker_still_revises_the_first_draft_only() -> None:
    assert [stub_verdict("[[REVISE]]", n).verdict for n in range(2)] == [
        Verdict.REVISE,
        Verdict.APPROVE,
    ]
