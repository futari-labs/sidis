import json
from pathlib import Path

from tools.live.env import Check
from tools.live.registry import REGISTRY, scenario
from tools.live.run import run_scenario


@scenario
async def _passing() -> list[Check]:
    return [Check("a", True)]


@scenario
async def _failing() -> list[Check]:
    return [Check("a", True), Check("b", False, "why")]


@scenario
async def _empty() -> list[Check]:
    return []


@scenario
async def _raises() -> list[Check]:
    raise RuntimeError("boom")


async def test_passing_scenario_writes_a_passing_report(tmp_path: Path) -> None:
    report = await run_scenario("_passing", tmp_path)
    assert report["passed"]
    assert json.loads((tmp_path / "_passing.json").read_text())["passed"]


async def test_failed_check_empty_checks_and_exceptions_all_fail(tmp_path: Path) -> None:
    for name in ("_failing", "_empty", "_raises"):
        report = await run_scenario(name, tmp_path)
        assert not report["passed"], name
        assert (tmp_path / f"{name}.json").exists()
    assert "boom" in json.loads((tmp_path / "_raises.json").read_text())["error"]


def teardown_module() -> None:
    for name in ("_passing", "_failing", "_empty", "_raises"):
        REGISTRY.pop(name, None)
