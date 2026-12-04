from pathlib import Path

import pytest

from sidis import crashpoints
from sidis.crashpoints import CRASH_POINTS, ENV_VAR, crashpoint

ROOT = Path(__file__).resolve().parents[1]


class Exited(Exception):
    pass


@pytest.fixture
def exits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    codes: list[int] = []

    def fake_exit(code: int) -> None:
        codes.append(code)
        raise Exited

    monkeypatch.setattr(crashpoints.os, "_exit", fake_exit)
    return codes


def test_does_nothing_when_unset(monkeypatch: pytest.MonkeyPatch, exits: list[int]) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    for point in CRASH_POINTS:
        crashpoint(point)  # type: ignore[arg-type]
    assert exits == []


def test_exits_137_at_the_named_point_only(
    monkeypatch: pytest.MonkeyPatch, exits: list[int]
) -> None:
    monkeypatch.setenv(ENV_VAR, "mid_graph")
    crashpoint("after_send")
    assert exits == []
    with pytest.raises(Exited):
        crashpoint("mid_graph")
    assert exits == [137]


def test_target_update_id_filters(monkeypatch: pytest.MonkeyPatch, exits: list[int]) -> None:
    monkeypatch.setenv(ENV_VAR, "before_receipt:2")
    crashpoint("before_receipt", 1)
    crashpoint("before_receipt", None)
    assert exits == []
    with pytest.raises(Exited):
        crashpoint("before_receipt", 2)


def test_unknown_point_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, "nope")
    with pytest.raises(ValueError):
        crashpoint("mid_graph")


def test_no_shipped_config_sets_the_crash_variable() -> None:
    candidates = [ROOT / ".env.example", *ROOT.glob("ops/launchd/*.plist")]
    for path in candidates:
        assert ENV_VAR not in path.read_text(), path
