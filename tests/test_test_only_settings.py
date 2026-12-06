import os
import subprocess
import sys
from pathlib import Path

import pytest

from sidis.config import guard_test_only_settings
from sidis.crashpoints import LIVE_RUN_ENV_VAR, TEST_ONLY_SETTINGS

ROOT = Path(__file__).resolve().parents[1]
NO_ENV_FILE = "/nonexistent/.env"


def test_registry_holds_every_known_test_only_setting() -> None:
    for name in (
        "SIDIS_CRASH_AT",
        "SIDIS_FAIL_RECEIPT_AT",
        "SIDIS_FAIL_TURN_AT",
        "SIDIS_TEST_MARKERS",
        "TEST_GATEWAY_HANDLE_AS_TASKS",
        "TEST_GATEWAY_HANDLER_DELAY",
        "TEST_HOLD_DELIVERY_FOR",
        "TEST_HOLD_BEFORE_SEND",
        "TEST_LOAD_STATE_WRITE",
    ):
        assert name in TEST_ONLY_SETTINGS


@pytest.mark.parametrize("name", TEST_ONLY_SETTINGS)
def test_guard_refuses_each_setting_outside_a_live_run(name: str) -> None:
    with pytest.raises(SystemExit) as exited:
        guard_test_only_settings({name: "true"}, NO_ENV_FILE)
    assert name in str(exited.value)


@pytest.mark.parametrize("name", TEST_ONLY_SETTINGS)
def test_guard_allows_each_setting_in_a_live_run(name: str) -> None:
    guard_test_only_settings({name: "true", LIVE_RUN_ENV_VAR: "1"}, NO_ENV_FILE)


def test_guard_allows_a_clean_environment() -> None:
    guard_test_only_settings({"LOG_PEPPER": "x"}, NO_ENV_FILE)


def test_guard_reads_the_env_file_and_ignores_name_case(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("test_gateway_handler_delay=0.5\n")
    with pytest.raises(SystemExit) as exited:
        guard_test_only_settings({}, str(env_file))
    assert "TEST_GATEWAY_HANDLER_DELAY" in str(exited.value)


ENTRY_POINTS = {
    "module": [sys.executable, "-m", "sidis", "run"],
    "console-script": [str(Path(sys.executable).parent / "sidis"), "run"],
}


@pytest.mark.parametrize("source", ["environment", "dotenv"])
@pytest.mark.parametrize("entry", ENTRY_POINTS)
@pytest.mark.parametrize("name", TEST_ONLY_SETTINGS)
def test_startup_exits_non_zero_naming_the_setting(
    name: str, entry: str, source: str, tmp_path: Path
) -> None:
    env = {k: v for k, v in os.environ.items() if k not in (*TEST_ONLY_SETTINGS, LIVE_RUN_ENV_VAR)}
    env.update({"TELEGRAM_BOT_TOKEN": "123456:TEST", "LOG_PEPPER": "x"})
    if source == "environment":
        env[name] = "1"
    else:
        (tmp_path / ".env").write_text(f"{name}=1\n")
    done = subprocess.run(
        ENTRY_POINTS[entry],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode != 0
    assert name in done.stderr


def test_no_shipped_config_sets_a_test_only_setting() -> None:
    launchd = [p for p in (ROOT / "ops" / "launchd").glob("*") if p.is_file()]
    for path in [ROOT / ".env.example", *launchd]:
        text = path.read_text().upper()
        for name in (*TEST_ONLY_SETTINGS, LIVE_RUN_ENV_VAR):
            assert name not in text, f"{path} sets {name}"
