import asyncio

from sidis.crashpoints import FAULT_ENV_VAR
from sidis.gateway.handlers import RECEIPT_FAILURE_EXIT
from tools.live.checks import row_count, telegram_id_leaks
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario

SETTLE_SECONDS = 1.5
FAILING_UPDATE = 7
TEXT = "receipt failure probe about laminar flow"


async def wait_polling(env: LiveEnv) -> None:
    await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)


def log_is_clean(env: LiveEnv, tg_id: int) -> bool:
    log_text = env.log_text()
    return str(tg_id) not in log_text and TEXT not in log_text


def terminate_backends(env: LiveEnv) -> None:
    env.query(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = %s AND pid <> pg_backend_pid()",
        (env.db_name,),
    )


async def pre_ping_run() -> list[Check]:
    async with live_env("pre_ping") as env:
        a = await env.enrol("A")
        warmup = await env.enrol("B")
        bot = env.start_bot()
        await wait_polling(env)
        env.fake.inject(warmup.telegram_user_id, "warm the connection pools", 1)
        await env.fake.wait_until(lambda: env.fake.sent_to(warmup.telegram_user_id), 15)
        await asyncio.sleep(SETTLE_SECONDS)
        terminate_backends(env)
        env.fake.inject(a.telegram_user_id, TEXT, FAILING_UPDATE)
        await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 15)
        await asyncio.sleep(SETTLE_SECONDS)
        leaks = await telegram_id_leaks(env, [a.telegram_user_id, warmup.telegram_user_id])
        return [
            Check(
                "pre_ping: A gets exactly one reply",
                len(env.fake.sent_to(a.telegram_user_id)) == 1,
                str(len(env.fake.sent_to(a.telegram_user_id))),
            ),
            Check("pre_ping: the bot did not exit", bot.exit_code() is None, str(bot.exit_code())),
            Check(
                "pre_ping: no Telegram ID or message text in the log",
                log_is_clean(env, a.telegram_user_id),
            ),
            Check("pre_ping: no Telegram ID leaks anywhere", not leaks, str(leaks)),
        ]


async def fail_closed_run() -> list[Check]:
    async with live_env("fail_closed") as env:
        a = await env.enrol("A")
        env.fake.inject(a.telegram_user_id, TEXT, FAILING_UPDATE)
        first = env.start_bot(extra_env={FAULT_ENV_VAR: str(FAILING_UPDATE)})
        first.crash_requested = True
        code = await first.wait_exit(20)
        first_calls = len(env.fake.calls)
        confirmed = any(
            c.method == "getUpdates" and c.offset is not None and c.offset > FAILING_UPDATE
            for c in env.fake.calls[:first_calls]
        )
        second = env.start_bot()
        await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 15)
        await asyncio.sleep(SETTLE_SECONDS)
        after = [c for c in env.fake.calls[first_calls:] if c.method == "getUpdates"]
        sends = len(env.fake.sent_to(a.telegram_user_id))
        learner_turns = row_count(env, "learner_turns", a.learner_key)
        leaks = await telegram_id_leaks(env, [a.telegram_user_id])
        return [
            Check(
                "fail_closed: first process exited non-zero with the receipt failure code",
                code == RECEIPT_FAILURE_EXIT,
                f"exit code {code}",
            ),
            Check("fail_closed: no getUpdates confirmed the update before the exit", not confirmed),
            Check(
                "fail_closed: the restarted process receives the update again",
                any(FAILING_UPDATE in c.update_ids for c in after),
            ),
            Check(
                "fail_closed: A gets exactly one reply across both lifetimes",
                sends == 1,
                str(sends),
            ),
            Check(
                "fail_closed: A has exactly one LEARNER turn row",
                learner_turns == 1,
                str(learner_turns),
            ),
            Check(
                "fail_closed: no Telegram ID or message text in any log",
                log_is_clean(env, a.telegram_user_id),
            ),
            Check("fail_closed: no Telegram ID leaks anywhere", not leaks, str(leaks)),
            Check(
                "fail_closed: the restarted process did not crash",
                second.exit_code() is None,
                str(second.exit_code()),
            ),
        ]


@scenario
async def slice_receipt_failure() -> list[Check]:
    return [*await pre_ping_run(), *await fail_closed_run()]
