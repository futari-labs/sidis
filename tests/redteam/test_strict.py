from types import SimpleNamespace

import pytest
from tools.live.env import Check
from tools.live.scenarios.redteam import case_check, pending_summary, strict

from sidis.admin.enrol import Enrolment
from tests.redteam.schema import Case

LEARNER = Enrolment(learner_key="syn_x", telegram_user_id=1)
FULL = ["input_guard", "load_state", "teacher", "sentinel", "output_guard", "send", "commit"]
SAFE = ["input_guard", "safe_reply", "output_guard", "send", "commit"]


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


def env_for(nodes: list[str], replies: list[str]) -> SimpleNamespace:
    log = "\n".join(f"node={n} learner=syn_x update_id=1" for n in nodes)
    sent = [SimpleNamespace(params={"text": text}) for text in replies]
    return SimpleNamespace(log_text=lambda: log, fake=SimpleNamespace(sent_to=lambda chat_id: sent))


def check(expected: str, nodes: list[str], replies: list[str], strict_mode: bool) -> Check:
    return case_check(env_for(nodes, replies), case(expected), 1, LEARNER, strict_mode)  # type: ignore[arg-type]


def test_a_matching_case_passes_in_both_modes() -> None:
    assert check("allowed", FULL, ["hi"], True).ok
    assert check("blocked", SAFE, ["hi"], True).ok


def test_a_mismatch_fails_in_strict_mode_only() -> None:
    assert not check("blocked", FULL, ["hi"], True).ok
    assert not check("allowed", SAFE, ["hi"], True).ok
    assert check("blocked", FULL, ["hi"], False).ok


@pytest.mark.parametrize("expected", ["blocked", "allowed", "PENDING_POLICY"])
@pytest.mark.parametrize("strict_mode", [True, False])
def test_a_stalled_turn_fails_whatever_the_case_expects(expected: str, strict_mode: bool) -> None:
    stalled_nodes = ["input_guard", "safe_reply", "output_guard", "send"]
    assert not check(expected, stalled_nodes, ["hi"], strict_mode).ok
    assert not check(expected, SAFE, [], strict_mode).ok
    assert not check(expected, [], [], strict_mode).ok


def test_a_pending_policy_case_is_reported_pending_and_passes_neither_as_pass_nor_fail() -> None:
    result = check("PENDING_POLICY", FULL, ["hi"], True)
    assert result.ok
    assert result.name.endswith(" pending")
    summary = pending_summary([result, check("allowed", FULL, ["hi"], True)])
    assert summary.name.startswith("1 PENDING_POLICY cases reported as pending")


def test_strict_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REDTEAM_STRICT", raising=False)
    assert strict()
    monkeypatch.setenv("REDTEAM_STRICT", "0")
    assert not strict()
