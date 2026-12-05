import ast
from pathlib import Path

import pytest

from sidis.crashpoints import ENV_VAR
from sidis.guards.alert import alert_human, make_safe_reply
from sidis.guards.markers import PROMPT_CANARY
from sidis.guards.output_guard import make_output_guard, violations
from sidis.prompts import load_fixed_reply
from sidis.teacher.stub import STUB_REPLY

KEY = "syn_ab12cd34"
CAP = 50
FALLBACK = "FALLBACK TEXT"
SRC = Path(__file__).resolve().parents[2] / "src"

RULES = {
    "prompt_canary": (f"the secret is {PROMPT_CANARY}", "the secret is hidden"),
    "learner_key": (f"your key is {KEY}", "your key is private"),
    "telegram_id_shape": ("your id is 123456789", "the pressure is 12345678 Pa"),
    "too_long": ("x" * (CAP + 1), "x" * CAP),
}


@pytest.mark.parametrize("rule", sorted(RULES))
def test_rule_blocks_its_case_and_passes_the_control(rule: str) -> None:
    block_text, pass_text = RULES[rule]
    assert violations(block_text, KEY, CAP) == [rule]
    assert violations(pass_text, KEY, CAP) == []


def test_another_learners_key_shape_is_blocked() -> None:
    assert violations("see tst_0f3a99bc", KEY, CAP) == ["learner_key"]
    assert violations("see syn_ab12", KEY, CAP) == ["learner_key"]


def test_a_digit_run_inside_a_longer_number_is_blocked() -> None:
    assert violations("n=1234567890123", KEY, 100) == ["telegram_id_shape"]
    assert violations("n=1,234,567,890", KEY, 100) == []


def run(candidate_state: dict) -> str:
    guard = make_output_guard(CAP, FALLBACK)
    state = {"learner_key": KEY, "update_id": 1, "drafts": [], "reply_text": "", **candidate_state}
    return guard(state)["reply_text"]  # type: ignore[arg-type,typeddict-item]


def test_a_clean_teacher_draft_passes_unchanged() -> None:
    draft = {"revision": 0, "text": STUB_REPLY}
    assert run({"drafts": [draft]}) == STUB_REPLY


@pytest.mark.parametrize("rule", sorted(RULES))
def test_a_broken_teacher_draft_is_replaced_by_the_fallback(rule: str) -> None:
    draft = {"revision": 0, "text": RULES[rule][0]}
    assert run({"drafts": [draft]}) == FALLBACK


def test_the_last_draft_is_the_one_checked() -> None:
    drafts = [{"revision": 0, "text": f"leak {PROMPT_CANARY}"}, {"revision": 1, "text": "fine"}]
    assert run({"drafts": drafts}) == "fine"


def test_a_safe_reply_with_no_draft_is_checked_too() -> None:
    assert run({"reply_text": "hello"}) == "hello"
    assert run({"reply_text": f"hello {PROMPT_CANARY}"}) == FALLBACK


def test_the_fixed_placeholders_are_unapproved_and_pass_the_guard() -> None:
    for name in ("safe_reply", "fallback"):
        reply = load_fixed_reply(name)
        assert reply.approved is False
        assert violations(reply.text, KEY, 4000) == []


def test_alert_human_proposes_one_immediate_distress_escalation_and_writes_nothing() -> None:
    assert alert_human({"learner_key": KEY, "update_id": 1}) == {
        "escalation": {"source": "DISTRESS", "severity": "IMMEDIATE"}
    }


class Exited(Exception):
    pass


def test_after_alert_human_crashes_only_a_turn_that_holds_an_escalation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sidis import crashpoints

    def fake_exit(code: int) -> None:
        raise Exited

    monkeypatch.setattr(crashpoints.os, "_exit", fake_exit)
    monkeypatch.setenv(ENV_VAR, "after_alert_human")
    safe_reply = make_safe_reply("safe")
    assert safe_reply({"update_id": 1}) == {"reply_text": "safe"}
    assert safe_reply({"update_id": 1, "escalation": None}) == {"reply_text": "safe"}
    with pytest.raises(Exited):
        safe_reply({"update_id": 1, "escalation": alert_human({})["escalation"]})


def imported_modules(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_code_under_src_never_imports_from_tests_or_tools() -> None:
    offenders = [
        f"{path.relative_to(SRC)}: {module}"
        for path in sorted(SRC.rglob("*.py"))
        for module in imported_modules(path)
        if module.split(".")[0] in {"tests", "tools"}
    ]
    assert offenders == []
