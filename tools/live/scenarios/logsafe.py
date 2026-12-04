import asyncio

import psycopg

from tools.live.env import Check, live_env
from tools.live.registry import scenario

MARKER = "forbidden-marker-about-bernoulli"
CHECK_VIOLATION = "23514"


def add_marker_check(db_name: str) -> None:
    with psycopg.connect(f"dbname={db_name}", autocommit=True) as conn:
        conn.execute(
            "ALTER TABLE raw.turn_text ADD CONSTRAINT live_probe "
            f"CHECK (position('{MARKER}' in body) = 0)"  # type: ignore[arg-type]
        )


async def database_error_run() -> list[Check]:
    async with live_env("db_error") as env:
        a = await env.enrol("A")
        add_marker_check(env.db_name)
        bot = env.start_bot()
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        env.fake.inject(a.telegram_user_id, f"please explain {MARKER}")
        failed = await _wait_for_log(env, "turn failed")
        log_text = env.log_text()
        return [
            Check("db_error: the failed turn is logged", failed),
            Check(
                "db_error: the log holds the error type and SQLSTATE",
                "CheckViolation" in log_text and f"sqlstate={CHECK_VIOLATION}" in log_text,
            ),
            Check("db_error: the marker text is not in the log", MARKER not in log_text),
            Check(
                "db_error: the Telegram ID is not in the log",
                str(a.telegram_user_id) not in log_text,
            ),
            Check("db_error: the bot did not exit", bot.exit_code() is None, str(bot.exit_code())),
        ]


async def refuse_to_start_run() -> list[Check]:
    async with live_env("refuse") as env:
        bot = env.start_bot(extra_env={"TEST_GATEWAY_HANDLE_AS_TASKS": "true"}, live_run=False)
        bot.crash_requested = True
        code = await bot.wait_exit(20)
        polled = env.fake.calls_to("getUpdates")
        return [
            Check("refuse: the process exits non-zero", code not in (None, 0), f"exit code {code}"),
            Check(
                "refuse: the message names the setting", _names(env, "TEST_GATEWAY_HANDLE_AS_TASKS")
            ),
            Check("refuse: no getUpdates call was made", not polled, str(len(polled))),
        ]


def _names(env, name: str) -> bool:
    return name in env.log_text()


async def _wait_for_log(env, needle: str, within: float = 20) -> bool:
    deadline = asyncio.get_running_loop().time() + within
    while asyncio.get_running_loop().time() < deadline:
        if needle in env.log_text():
            return True
        await asyncio.sleep(0.1)
    return False


@scenario
async def logsafe() -> list[Check]:
    return [*await database_error_run(), *await refuse_to_start_run()]
