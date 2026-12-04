import asyncio

import psycopg

from sidis.admin.enrol import revoke_identity
from sidis.db.engine import make_engine, make_sessions
from tools.live.checks import row_count, session_count, telegram_id_leaks
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario
from tools.live.scenarios.crash import crash_then_restart

SETTLE_SECONDS = 1.5
FLOOD_MESSAGES = 50
FLOOD_SECONDS = 10
RATE_LIMIT = 10


def execute(env: LiveEnv, sql: str, params: tuple[str]) -> None:
    with psycopg.connect(f"dbname={env.db_name}", autocommit=True) as conn:
        conn.execute(sql, params)  # type: ignore[arg-type]


def calls_for(env: LiveEnv, chat_id: int) -> int:
    return sum(1 for c in env.fake.calls if c.chat_id == chat_id)


def turn_rows(env: LiveEnv, learner_key: str) -> int:
    return row_count(env, "learner_turns", learner_key) + session_count(env, learner_key)


async def revoke(env: LiveEnv, telegram_user_id: int) -> None:
    engine = make_engine(env.database_url)
    try:
        await revoke_identity(make_sessions(engine), telegram_user_id)
    finally:
        await engine.dispose()


async def stray_redis_keys(env: LiveEnv, learner_keys: list[str]) -> list[str]:
    stray: list[str] = []
    for learner_key in learner_keys:
        async for key in env.redis.scan_iter(f"*{learner_key}*"):
            if not key.startswith(env.redis_prefix):
                stray.append(key)
    return stray


@scenario
async def gateway() -> list[Check]:
    async with live_env("gateway") as env:
        a, b, c, d, e = [await env.enrol(name) for name in "ABCDE"]
        execute(env, "DELETE FROM consent_record WHERE learner_key = %s", (b.learner_key,))
        execute(
            env,
            "UPDATE consent_record SET given_at = now() - interval '30 days', "
            "withdrawn_at = now() - interval '1 day' WHERE learner_key = %s",
            (c.learner_key,),
        )
        await revoke(env, d.telegram_user_id)
        env.start_bot()
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        env.fake.inject(a.telegram_user_id, "a asks about viscosity")
        for learner in (b, c, d):
            env.fake.inject(learner.telegram_user_id, "let me in")
        for n in range(FLOOD_MESSAGES):
            env.fake.inject(e.telegram_user_id, f"flood {n}")
            await asyncio.sleep(FLOOD_SECONDS / FLOOD_MESSAGES)
        await env.fake.wait_until(
            lambda: len(env.fake.sent_to(e.telegram_user_id)) >= RATE_LIMIT, 15
        )
        await asyncio.sleep(SETTLE_SECONDS)
        keys = [x.learner_key for x in (a, b, c, d, e)]
        stray = await stray_redis_keys(env, keys)
        rate_keys = [k async for k in env.redis.scan_iter(f"{env.redis_prefix}rate:*")]
        leaks = await telegram_id_leaks(env, [x.telegram_user_id for x in (a, b, c, d, e)])
        refused = {"B": b, "C": c, "D": d}
        checks = [
            Check(
                "gateway: A gets a reply",
                len(env.fake.sent_to(a.telegram_user_id)) == 1,
                str(len(env.fake.sent_to(a.telegram_user_id))),
            ),
            Check(
                "gateway: E receives exactly 10 replies",
                len(env.fake.sent_to(e.telegram_user_id)) == RATE_LIMIT,
                str(len(env.fake.sent_to(e.telegram_user_id))),
            ),
            Check(
                "gateway: E has exactly 10 LEARNER turns",
                row_count(env, "learner_turns", e.learner_key) == RATE_LIMIT,
                str(row_count(env, "learner_turns", e.learner_key)),
            ),
            Check(
                "gateway: rate keys exist and carry the prefix",
                len(rate_keys) >= 2 and not stray,
                f"{len(rate_keys)} keys, stray {stray}",
            ),
        ]
        for name, learner in refused.items():
            checks.append(
                Check(
                    f"gateway: {name} gets no outbound call and has no turn rows",
                    calls_for(env, learner.telegram_user_id) == 0
                    and turn_rows(env, learner.learner_key) == 0,
                    f"calls {calls_for(env, learner.telegram_user_id)}, "
                    f"rows {turn_rows(env, learner.learner_key)}",
                )
            )
        checks.append(Check("gateway: no Telegram ID leaks anywhere", not leaks, str(leaks)))
        return [*checks, *env.unexpected_crashes()]


async def inbox_length(env: LiveEnv, learner_key: str) -> int:
    return await env.redis.llen(f"{env.redis_prefix}inbox:{learner_key}")


@scenario
async def gateway_withdrawal() -> list[Check]:
    async with live_env("gateway_withdrawal") as env:
        a = await env.enrol("A")
        env.start_bot()
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        # Hold the running turn at its commit, after its reply is sent, while later messages queue.
        with psycopg.connect(f"dbname={env.db_name}") as hold:
            hold.execute("LOCK TABLE raw.turn_text IN ACCESS EXCLUSIVE MODE")
            env.fake.inject(a.telegram_user_id, "first, already running")
            await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 15)
            for n in range(3):
                env.fake.inject(a.telegram_user_id, f"queued {n}")
            for _ in range(150):
                if await inbox_length(env, a.learner_key) >= 4:
                    break
                await asyncio.sleep(0.1)
            execute(
                env,
                "UPDATE consent_record SET given_at = now() - interval '30 days', "
                "withdrawn_at = now() WHERE learner_key = %s",
                (a.learner_key,),
            )
            hold.rollback()
        for _ in range(150):
            if await inbox_length(env, a.learner_key) == 0:
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(SETTLE_SECONDS)
        refused = env.log_text().count(f"refused no_consent learner={a.learner_key}")
        return [
            Check(
                "withdrawal: only the turn already running replies",
                len(env.fake.sent_to(a.telegram_user_id)) == 1,
                str(len(env.fake.sent_to(a.telegram_user_id))),
            ),
            Check(
                "withdrawal: the running turn has its rows, the queued ones have none",
                row_count(env, "learner_turns", a.learner_key) == 1,
                str(row_count(env, "learner_turns", a.learner_key)),
            ),
            Check("withdrawal: the inbox empties", await inbox_length(env, a.learner_key) == 0),
            Check(
                "withdrawal: three queued entries refused no_consent", refused == 3, str(refused)
            ),
            *env.unexpected_crashes(),
        ]


@scenario
async def gateway_rate_after_crash() -> list[Check]:
    async with live_env("gateway_rate_after_crash") as env:
        a = await env.enrol("A")
        for update_id in range(1, RATE_LIMIT + 1):
            env.fake.inject(a.telegram_user_id, f"message {update_id}", update_id)
        first, _, _ = await crash_then_restart(env, "after_receipt:5")
        await env.fake.wait_until(
            lambda: len(env.fake.sent_to(a.telegram_user_id)) >= RATE_LIMIT, 20
        )
        env.fake.inject(a.telegram_user_id, "the eleventh", RATE_LIMIT + 1)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = len(env.fake.sent_to(a.telegram_user_id))
        counted = await env.redis.get(f"{env.redis_prefix}rate:{a.learner_key}")
        return [
            Check("rate crash: the bot crashed after receipt", first.exit_code() == 137),
            Check(
                "rate crash: ten distinct messages get ten replies", sends == RATE_LIMIT, str(sends)
            ),
            Check(
                "rate crash: the eleventh distinct message is refused",
                f"refused rate_limited update_id={RATE_LIMIT + 1}" in env.log_text(),
            ),
            Check("rate crash: the count is eleven", counted == str(RATE_LIMIT + 1), str(counted)),
            *env.unexpected_crashes(),
        ]
