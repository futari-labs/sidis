import pytest

from sidis.crashpoints import TEST_MARKERS_ENV_VAR
from sidis.graph.state import TurnState
from sidis.guards.input_guard import classify, is_distress
from sidis.guards.markers import DISTRESS_MARKER, honoured_markers
from sidis.sentinel.stub import REVISE_MARKER, scripted_verdicts, stub_sentinel, verdicts_marker

VERDICTS = verdicts_marker("REVISE", "ESCALATE")


@pytest.fixture
def flag_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TEST_MARKERS_ENV_VAR, raising=False)


def test_distress_marker_is_ordinary_text_without_the_flag(flag_unset: None) -> None:
    text = f"{DISTRESS_MARKER} hello"
    assert not is_distress(text)
    assert classify(text) == ("ok", [])


def test_distress_marker_fires_with_the_flag() -> None:
    assert is_distress(f"{DISTRESS_MARKER} hello")
    assert classify(f"{DISTRESS_MARKER} hello") == ("distress", ["distress_marker"])


def test_verdict_markers_script_nothing_without_the_flag(flag_unset: None) -> None:
    assert scripted_verdicts(VERDICTS) == []
    assert scripted_verdicts(REVISE_MARKER) == []


def test_verdict_markers_script_verdicts_with_the_flag() -> None:
    assert [v.value for v in scripted_verdicts(VERDICTS)] == ["REVISE", "ESCALATE"]
    assert [v.value for v in scripted_verdicts(REVISE_MARKER)] == ["REVISE"]


@pytest.mark.parametrize("text", [VERDICTS, REVISE_MARKER])
def test_stub_sentinel_approves_a_marked_message_without_the_flag(
    flag_unset: None, text: str
) -> None:
    state: TurnState = {"text": text, "drafts": ["draft"], "reviews": []}  # type: ignore[typeddict-item]
    assert stub_sentinel(state)["reviews"][0]["verdict"] == "APPROVE"


@pytest.mark.parametrize("value", ["", "0", "false", "no", "yes please"])
def test_only_one_or_true_turns_the_flag_on(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(TEST_MARKERS_ENV_VAR, value)
    assert honoured_markers("text") == ""


@pytest.mark.parametrize("value", ["1", "true", "TRUE"])
def test_flag_values_that_turn_it_on(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(TEST_MARKERS_ENV_VAR, value)
    assert honoured_markers("text") == "text"
