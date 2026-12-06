import json
import tempfile
from pathlib import Path

import aiohttp
import pytest
from tools.live import env as live_env_module
from tools.live.env import Check, live_env
from tools.live.registry import REGISTRY, scenario
from tools.live.run import run_scenario

WORKDIRS: list[Path] = []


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
    for name in ("_passing", "_failing", "_empty", "_raises", "_one_fake_call"):
        REGISTRY.pop(name, None)


@scenario
async def _one_fake_call() -> list[Check]:
    async with live_env("probe") as env:
        async with aiohttp.ClientSession() as http:
            await http.post(f"{env.fake.base_url}/bot123456:TEST/getMe")
        WORKDIRS.append(env.workdir)
        assert env.workdir.is_dir()
        return [Check("a", True)]


async def test_live_env_removes_its_workdir(tmp_path: Path) -> None:
    await run_scenario("_one_fake_call", tmp_path)
    assert WORKDIRS
    assert not any(workdir.exists() for workdir in WORKDIRS)


async def test_live_env_removes_its_workdir_when_seeding_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing_seed(*_: object) -> None:
        raise RuntimeError("seed failed")

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(live_env_module, "seed_synthetic_chunk", failing_seed)
    with pytest.raises(RuntimeError, match="seed failed"):
        async with live_env("seed_fails"):
            pass
    assert live_workdirs(tmp_path) == []


def live_workdirs(root: Path) -> list[Path]:
    return list(root.glob("sidis_live_*"))


async def test_report_keeps_the_raw_fake_server_call_list(tmp_path: Path) -> None:
    await run_scenario("_one_fake_call", tmp_path)
    report = json.loads((tmp_path / "_one_fake_call.json").read_text())
    (recorded,) = report["calls"]
    assert recorded["label"] == "probe"
    assert [call["method"] for call in recorded["calls"]] == ["getMe"]
