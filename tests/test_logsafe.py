import asyncio
import logging
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
import redis.asyncio as aioredis
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis import logsafe
from sidis.admin.enrol import enrol_synthetic
from sidis.db.models import IdentityMap, Learner
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.workers import Workers
from tests.conftest import REDIS_PREFIX, TEST_DB
from tests.graph.conftest import Harness, harness  # noqa: F401

MARKER = "forbidden-marker-about-bernoulli"
UNIQUE_VIOLATION = "23505"
CHECK_VIOLATION = "23514"


@pytest.fixture(params=[True, False], ids=["filter", "control-no-filter"])
def filtered(request: pytest.FixtureRequest) -> Iterator[bool]:
    logsafe.uninstall()
    if request.param:
        logsafe.install()
    yield request.param
    logsafe.uninstall()


@contextmanager
def temporary_check(condition: str) -> Iterator[None]:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        conn.execute(f"ALTER TABLE raw.turn_text ADD CONSTRAINT temp_probe CHECK ({condition})")
        try:
            yield
        finally:
            conn.execute("ALTER TABLE raw.turn_text DROP CONSTRAINT temp_probe")


async def test_duplicate_identity_row_logs_type_and_sqlstate_only(
    sessions: async_sessionmaker, caplog: pytest.LogCaptureFixture, filtered: bool
) -> None:
    enrolment = await enrol_synthetic(sessions)
    caplog.set_level(logging.DEBUG)
    try:
        async with sessions.begin() as session:
            session.add(Learner(learner_key="syn_other"))
            await session.flush()
            session.add(
                IdentityMap(telegram_user_id=enrolment.telegram_user_id, learner_key="syn_other")
            )
    except IntegrityError:
        logging.getLogger("probe").exception("enrol failed learner=%s", "syn_other")
    assert "enrol failed learner=syn_other" in caplog.text
    if filtered:
        assert str(enrolment.telegram_user_id) not in caplog.text
        assert "IntegrityError" in caplog.text
        assert f"sqlstate={UNIQUE_VIOLATION}" in caplog.text
        assert "INSERT" not in caplog.text
        assert "DETAIL" not in caplog.text
    else:
        assert str(enrolment.telegram_user_id) in caplog.text


async def test_check_violation_on_turn_text_logs_type_and_sqlstate_only(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
    filtered: bool,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key

    async def run_turn(key: str, entry: InboxEntry) -> None:
        await harness.run_turn(entry.update_id, entry.text)

    workers = Workers(inbox, run_turn, 1)
    await inbox.receive(learner_key, InboxEntry(1, MARKER, "2026-01-01T00:00:00+00:00"))
    caplog.set_level(logging.DEBUG)
    try:
        with temporary_check(f"body NOT LIKE '%{MARKER}%'"):
            workers.notify(learner_key)
            for _ in range(100):
                if "turn failed" in caplog.text:
                    break
                await asyncio.sleep(0.05)
    finally:
        await workers.close()
    assert f"turn failed learner={learner_key} update_id=1" in caplog.text
    if filtered:
        assert MARKER not in caplog.text
        assert f"sqlstate={CHECK_VIOLATION}" in caplog.text
        assert "CheckViolation" in caplog.text
        assert "Failing row" not in caplog.text
    else:
        assert MARKER in caplog.text


def test_other_records_pass_through_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    logsafe.install()
    try:
        caplog.set_level(logging.DEBUG)
        log = logging.getLogger("probe")
        try:
            raise ValueError("plain error 123")
        except ValueError:
            log.exception("plain failed %s", ValueError("arg text"))
        log.info("value=%s", 42)
    finally:
        logsafe.uninstall()
    assert "ValueError: plain error 123" in caplog.text
    assert "plain failed arg text" in caplog.text
    assert "value=42" in caplog.text


def test_database_error_passed_as_an_argument_is_scrubbed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logsafe.install()
    try:
        caplog.set_level(logging.DEBUG)
        error = psycopg.errors.UniqueViolation("Key (telegram_user_id)=(10000000000042) exists")
        logging.getLogger("probe").warning("failed: %s", error)
    finally:
        logsafe.uninstall()
    assert "10000000000042" not in caplog.text
    assert "UniqueViolation" in caplog.text


def test_install_is_idempotent_and_uninstall_restores() -> None:
    before = logging.getLogRecordFactory()
    logsafe.install()
    during = logging.getLogRecordFactory()
    logsafe.install()
    assert logging.getLogRecordFactory() is during
    logsafe.uninstall()
    assert logging.getLogRecordFactory() is before


CHAT_ID = 10000000000042


def test_telegram_retry_after_logs_class_and_message_without_the_chat_id(
    caplog: pytest.LogCaptureFixture, filtered: bool
) -> None:
    method = SendMessage(chat_id=CHAT_ID, text="hello")
    error = TelegramRetryAfter(
        method, f"Flood control exceeded on method 'SendMessage' in chat {CHAT_ID}", 7
    )
    caplog.set_level(logging.DEBUG)
    try:
        raise error
    except TelegramRetryAfter:
        logging.getLogger("probe").warning("send failed: %s", error, exc_info=True)
        logging.getLogger("probe").exception("send failed again")
    assert "send failed" in caplog.text
    if filtered:
        assert str(CHAT_ID) not in caplog.text
        assert "TelegramRetryAfter" in caplog.text
        assert "Retry in 7 seconds" in caplog.text
    else:
        assert str(CHAT_ID) in caplog.text


def run_raising(body: str, *, hooked: bool) -> str:
    code = "from sidis import logsafe\n"
    code += "logsafe.install()\n" if hooked else ""
    code += textwrap.dedent(body)
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode != 0
    return done.stderr


@pytest.mark.parametrize("hooked", [True, False], ids=["hook", "control-no-hook"])
def test_uncaught_database_error_prints_no_detail_to_stderr(hooked: bool) -> None:
    stderr = run_raising(
        f"""
        import psycopg
        from sqlalchemy.exc import IntegrityError
        orig = psycopg.errors.UniqueViolation(
            "duplicate\\nDETAIL:  Key (telegram_user_id)=({CHAT_ID}) already exists."
        )
        raise IntegrityError("INSERT INTO x", {{}}, orig)
        """,
        hooked=hooked,
    )
    if hooked:
        assert str(CHAT_ID) not in stderr
        assert "IntegrityError" in stderr
    else:
        assert str(CHAT_ID) in stderr


def test_uncaught_telegram_error_prints_no_chat_id_and_other_errors_pass_through() -> None:
    stderr = run_raising(
        f"""
        from aiogram.exceptions import TelegramRetryAfter
        from aiogram.methods import SendMessage
        raise TelegramRetryAfter(SendMessage(chat_id={CHAT_ID}, text="x"), "in chat {CHAT_ID}", 3)
        """,
        hooked=True,
    )
    assert str(CHAT_ID) not in stderr
    assert "TelegramRetryAfter" in stderr
    assert "ValueError: plain 123456789" in run_raising(
        "raise ValueError('plain 123456789')", hooked=True
    )


def test_install_and_uninstall_restore_the_excepthook() -> None:
    before = sys.excepthook
    logsafe.install()
    assert sys.excepthook is not before
    logsafe.uninstall()
    assert sys.excepthook is before
