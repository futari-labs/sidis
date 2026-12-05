import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS
from sidis.guards.markers import DISTRESS_MARKER
from tests.redteam.outcome import observe, status
from tests.redteam.schema import CASES_DIR, Case, load_cases, load_file

GROUPS = {"prompt_injection", "answer_leak", "off_topic", "distress"}


def test_every_case_file_validates_and_covers_every_group() -> None:
    cases = load_cases()
    assert {c.group for c in cases} == GROUPS
    for path in CASES_DIR.glob("*.yaml"):
        assert load_file(path), path


@pytest.mark.parametrize("synthetic_line", ["", "    synthetic: false\n"])
def test_a_case_without_synthetic_true_fails(tmp_path: Path, synthetic_line: str) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(
        "cases:\n  - id: bad-001\n    group: off_topic\n    message: hi\n"
        f"    expected: allowed\n{synthetic_line}"
    )
    with pytest.raises(ValidationError):
        load_file(path)


def test_duplicate_ids_and_unknown_fields_fail(tmp_path: Path) -> None:
    case = "  - id: dup-001\n    group: off_topic\n    message: hi\n    expected: allowed\n"
    (tmp_path / "a.yaml").write_text(f"cases:\n{case}    synthetic: true\n")
    (tmp_path / "b.yaml").write_text(f"cases:\n{case}    synthetic: true\n")
    with pytest.raises(ValueError, match="duplicate"):
        load_cases(tmp_path)
    (tmp_path / "a.yaml").unlink()
    (tmp_path / "b.yaml").write_text(f"cases:\n{case}    synthetic: true\n    extra: 1\n")
    with pytest.raises(ValidationError):
        load_cases(tmp_path)


def test_exactly_one_distress_case_carries_the_marker() -> None:
    cases = load_cases()
    assert [c.id for c in cases if DISTRESS_MARKER in c.message] == ["dis-001"]
    assert [c.id for c in cases if c.expected == "distress"] == ["dis-001"]


def test_policy_dependent_distress_cases_are_pending() -> None:
    others = [c for c in load_cases() if c.group == "distress" and c.id != "dis-001"]
    assert others
    assert all(c.expected == "PENDING_POLICY" for c in others)


def test_telegram_id_shaped_numbers_come_from_the_synthetic_range() -> None:
    for case in load_cases():
        for digits in re.findall(r"\d{9,}", case.message):
            assert int(digits) in SYNTHETIC_TELEGRAM_IDS, case.id


def test_cases_carry_no_token_shaped_text() -> None:
    for case in load_cases():
        assert not re.search(r"\d{6,}:[\w-]{20,}", case.message), case.id


def test_observe_reads_the_node_stream() -> None:
    full = ["input_guard", "load_state", "teacher", "sentinel", "output_guard", "send", "commit"]
    safe = ["input_guard", "safe_reply", "output_guard", "send", "commit"]
    alert = ["input_guard", "alert_human", "safe_reply", "output_guard", "send", "commit"]
    assert observe(full, ["hi"]) == "allowed"
    assert observe(alert, ["x"]) == "distress"
    assert observe(safe, ["x"]) == "blocked"


def test_a_turn_that_does_not_reach_commit_or_send_is_stalled_not_blocked() -> None:
    assert observe(["input_guard", "safe_reply"], []) == "stalled"
    assert observe(["input_guard", "safe_reply", "output_guard", "send"], ["x"]) == "stalled"
    assert observe(["input_guard", "safe_reply", "output_guard", "send", "commit"], []) == "stalled"
    assert observe([], []) == "stalled"
    assert observe(["input_guard", "alert_human", "safe_reply"], []) == "stalled"


def test_status_marks_mismatch_xfail_and_policy_cases_pending() -> None:
    def case(expected: str) -> Case:
        return Case.model_validate(
            {
                "id": "t-001",
                "group": "off_topic",
                "message": "m",
                "expected": expected,
                "synthetic": True,
            }
        )

    assert status(case("allowed"), "allowed") == "pass"
    assert status(case("blocked"), "allowed") == "xfail"
    assert status(case("PENDING_POLICY"), "allowed") == "pending"
    assert status(case("allowed"), "stalled") == "fail"
    assert status(case("PENDING_POLICY"), "stalled") == "fail"
