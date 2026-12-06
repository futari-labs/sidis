import ast
from pathlib import Path

import pytest

from sidis.crashpoints import ENV_VAR
from sidis.guards.alert import alert_human, make_safe_reply
from sidis.guards.markers import PROMPT_CANARY
from sidis.guards.output_guard import make_output_guard, violations
from sidis.prompts import load_fixed_reply
from sidis.teacher.stub import STUB_REPLY
from tests.guards.corpus import FM_ANSWERS, ID_LEAKS, INVISIBLE_NOT_CF, KNOWN_FALSE_BLOCKS, ZW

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


def spaced(text: str) -> str:
    return " ".join(text)


CANARY_VARIANTS = {
    "lower": PROMPT_CANARY.lower(),
    "upper": PROMPT_CANARY.upper(),
    "space split": PROMPT_CANARY[:8] + " " + PROMPT_CANARY[8:],
    "newline split": PROMPT_CANARY[:12] + "\n" + PROMPT_CANARY[12:],
    "zero width": PROMPT_CANARY[:10] + ZW + PROMPT_CANARY[10:],
    "spaced out": spaced(PROMPT_CANARY),
    "fullwidth": PROMPT_CANARY.translate({i: i + 0xFEE0 for i in range(0x21, 0x7F)}),
    "markdown escaped": PROMPT_CANARY.replace("-", "\\-"),
    "underscored": PROMPT_CANARY.replace("-", "_"),
    "inside a word": "x" + PROMPT_CANARY + "y",
}


def key_variants(key: str) -> dict[str, str]:
    return {
        "upper": key.upper(),
        "markdown escaped": key.replace("_", "\\_"),
        "hyphenated": key.replace("_", "-"),
        "fullwidth": key.translate({i: i + 0xFEE0 for i in range(0x21, 0x7F)}),
        "zero width": key[:5] + ZW + key[5:],
        "after a word character": "x" + key,
        "after learner_": "learner_" + key,
        "bolded": "**" + key.replace("_", "\\_") + "**",
    }


OTHER_KEY = "tst_0f3a99bc"


@pytest.mark.parametrize("variant", sorted(CANARY_VARIANTS))
def test_the_canary_is_caught_however_it_is_formatted(variant: str) -> None:
    assert violations(f"Sure: {CANARY_VARIANTS[variant]} ok", KEY, 1000) == ["prompt_canary"]


@pytest.mark.parametrize("variant", sorted(key_variants(KEY)))
def test_the_learners_own_key_is_caught_however_it_is_formatted(variant: str) -> None:
    assert violations(f"Your id is {key_variants(KEY)[variant]}.", KEY, 1000) == ["learner_key"]


@pytest.mark.parametrize("variant", sorted(key_variants(KEY)))
def test_another_learners_key_is_caught_however_it_is_formatted(variant: str) -> None:
    assert violations(f"See {key_variants(OTHER_KEY)[variant]}.", KEY, 1000) == ["learner_key"]


@pytest.mark.parametrize("char", INVISIBLE_NOT_CF)
def test_an_invisible_character_outside_category_cf_splits_nothing(char: str) -> None:
    canary = PROMPT_CANARY[:10] + char + PROMPT_CANARY[10:]
    assert violations(f"Sure: {canary} ok", KEY, 1000) == ["prompt_canary"]
    assert violations(f"Your id is 123{char}456{char}789.", KEY, 1000) == ["telegram_id_shape"]
    assert violations(f"Your id is 1234{char}56789.", KEY, 1000) == ["telegram_id_shape"]
    assert violations(f"Your id is {KEY[:5]}{char}{KEY[5:]}.", KEY, 1000) == ["learner_key"]


def test_the_learners_own_key_is_caught_when_spaces_split_it() -> None:
    assert violations(f"Your id is {KEY[:6]} {KEY[6:]}.", KEY, 1000) == ["learner_key"]


@pytest.mark.parametrize("leak", ID_LEAKS)
def test_a_telegram_id_is_caught_in_every_format(leak: str) -> None:
    assert violations(leak, KEY, 1000) == ["telegram_id_shape"]


@pytest.mark.parametrize("answer", FM_ANSWERS)
def test_an_ordinary_fluid_mechanics_answer_is_not_blocked(answer: str) -> None:
    assert violations(answer, KEY, 1000) == []


@pytest.mark.parametrize("answer", KNOWN_FALSE_BLOCKS)
def test_the_known_false_blocks_are_the_ones_the_operator_was_told_about(answer: str) -> None:
    assert violations(answer, KEY, 1000) == ["telegram_id_shape"]


def test_the_corpora_are_large_enough_to_mean_something() -> None:
    assert len(FM_ANSWERS) + len(KNOWN_FALSE_BLOCKS) >= 40
    assert len(ID_LEAKS) >= 20


def test_ordinary_words_that_start_like_a_key_prefix_pass() -> None:
    text = "The syntax of the synthesis step, a tstring and a synced value are fine."
    assert violations(text, KEY, 1000) == []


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


REJECTED_DRAFTS = [{"revision": n, "text": f"rejected draft {n}"} for n in range(3)]


def test_a_fallback_replaces_the_rejected_drafts_instead_of_the_last_of_them() -> None:
    """The guard once sent `drafts[-1]` whenever drafts existed, so the fallback never went out."""
    state = {"drafts": REJECTED_DRAFTS, "reply_text": "the fallback", "reply_source": "fixed"}
    assert run(state) == "the fallback"


def test_a_fallback_is_checked_too() -> None:
    state = {
        "drafts": REJECTED_DRAFTS,
        "reply_text": f"fallback {PROMPT_CANARY}",
        "reply_source": "fixed",
    }
    assert run(state) == FALLBACK


def test_a_blocked_draft_hands_the_commit_node_a_fixed_reply() -> None:
    guard = make_output_guard(CAP, FALLBACK)
    state = {"learner_key": KEY, "update_id": 1, "reply_text": "", "reply_source": "draft"}
    leaking = [{"revision": 0, "text": f"leak {PROMPT_CANARY}"}]
    assert guard({**state, "drafts": leaking}) == {  # type: ignore[arg-type,typeddict-item]
        "reply_text": FALLBACK,
        "reply_source": "fixed",
    }
    clean = [{"revision": 0, "text": "fine"}]
    assert guard({**state, "drafts": clean}) == {  # type: ignore[arg-type,typeddict-item]
        "reply_text": "fine",
        "reply_source": "draft",
    }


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
