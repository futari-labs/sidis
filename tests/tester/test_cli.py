import asyncio
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from sidis.admin.enrol import enrol_synthetic
from tests.conftest import TEST_DB
from tests.tester.ids import X, Y

CONSOLE_SCRIPT = Path(sys.executable).parent / "sidis"
Run = Callable[..., subprocess.CompletedProcess[str]]


@pytest.fixture
def run(database_url: str, tmp_path: Path) -> Run:
    def invoke(*argv: str, listed: str = "") -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "DATABASE_URL": database_url,
            "TELEGRAM_BOT_TOKEN": "123456:TEST",
            "LOG_PEPPER": "pepper",
            "ADMIN_TELEGRAM_IDS": listed,
        }
        return subprocess.run(
            [str(CONSOLE_SCRIPT), *argv],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
        )

    return invoke


def query(sql: str) -> list[tuple]:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        return conn.execute(sql).fetchall()  # type: ignore[arg-type]


def test_enrol_testers_prints_keys_only_and_a_rerun_reports_no_changes(
    engine: AsyncEngine, run: Run
) -> None:
    listed = f"{X},{Y}"
    first = run("enrol-testers", listed=listed)
    assert first.returncode == 0, first.stderr
    keys = [line.split()[1] for line in first.stdout.splitlines()]
    assert len(keys) == 2 and all(k.startswith("tst_") for k in keys)
    second = run("enrol-testers", listed=listed)
    assert second.stdout.strip() == "no changes"
    for result in (first, second):
        assert str(X) not in result.stdout + result.stderr
        assert str(Y) not in result.stdout + result.stderr
    third = run("enrol-testers", listed=str(X))
    assert third.stdout.split()[0] == "revoked"
    assert query("SELECT count(*) FROM identity.identity_map WHERE revoked_at IS NOT NULL") == [
        (1,)
    ]
    assert query("SELECT count(*) FROM consent_record WHERE withdrawn_at IS NOT NULL") == [(1,)]


def test_enrol_testers_takes_no_ids_as_arguments(engine: AsyncEngine, run: Run) -> None:
    result = run("enrol-testers", str(X))
    assert result.returncode != 0
    assert query("SELECT count(*) FROM identity.identity_map") == [(0,)]


@contextmanager
def colliding_insert_trigger() -> Iterator[None]:
    """Make each new identity_map row reuse an existing ID, forcing a real collision."""
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        conn.execute(
            "CREATE FUNCTION force_collision() RETURNS trigger LANGUAGE plpgsql AS "
            f"$$ BEGIN NEW.telegram_user_id := {X}; RETURN NEW; END $$"
        )
        conn.execute(
            "CREATE TRIGGER force_collision BEFORE INSERT ON identity.identity_map "
            "FOR EACH ROW EXECUTE FUNCTION force_collision()"
        )
        try:
            yield
        finally:
            conn.execute("DROP TRIGGER force_collision ON identity.identity_map")
            conn.execute("DROP FUNCTION force_collision()")


async def test_an_identity_collision_through_the_console_script_prints_no_id(
    sessions: async_sessionmaker, run: Run
) -> None:
    await enrol_synthetic(sessions, telegram_user_id=X)
    with colliding_insert_trigger():
        result = run("enrol-synthetic")
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "sqlstate=23505" in output
    assert str(X) not in output
    assert "DETAIL" not in output


async def test_the_same_collision_leaks_the_id_without_the_console_script_protection(
    sessions: async_sessionmaker, database_url: str, tmp_path: Path
) -> None:
    await enrol_synthetic(sessions, telegram_user_id=X)
    result = await asyncio.to_thread(run_unprotected, database_url, tmp_path)
    assert str(X) in result.stdout + result.stderr


def run_unprotected(database_url: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    code = (
        "import asyncio; from sidis.cli import _enrol_synthetic; asyncio.run(_enrol_synthetic(1))"
    )
    with colliding_insert_trigger():
        return subprocess.run(
            [sys.executable, "-c", code],
            env={**os.environ, "DATABASE_URL": database_url},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
        )


def test_rejected_arguments_are_never_echoed(run: Run) -> None:
    secret = str(X)
    for argv in (("enrol-testers", secret), ("seed-chunk", secret), (secret,)):
        result = run(*argv)
        assert result.returncode == 2
        output = result.stdout + result.stderr
        assert secret not in output
        assert not any(secret[i : i + 6] in output for i in range(len(secret) - 5))
    assert "takes no arguments" in run("enrol-testers", secret).stderr


def test_stock_argparse_would_echo_the_argument() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import argparse,sys;argparse.ArgumentParser(prog='sidis').parse_args(sys.argv[1:])",
            str(X),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert str(X) in result.stderr
