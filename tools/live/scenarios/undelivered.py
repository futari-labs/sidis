import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import Enrolment, revoke_identity
from sidis.crashpoints import HOLD_SEND_ENV_VAR
from sidis.db.engine import make_engine, make_sessions
from tools.live.checks import check, node_runs, telegram_id_leaks, turn_counts
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario
from tools.live.scenarios.crash import CRASH_EXIT, crash_then_restart, inbox_length, wait_polling

SETTLE_SECONDS = 1.0
HOLD_SECONDS = "2.0"


def prefixed(label: str, checks: list[Check]) -> list[Check]:
    return [Check(f"{label}: {c.name}", c.ok, c.detail) for c in checks]


def teacher_rows(env: LiveEnv, learner: Enrolment) -> list[tuple[str, bool]]:
    rows = env.query(
        "SELECT t.turn_status::text, t.pedagogically_relevant FROM conversation_turn t "
        "JOIN session s USING (session_id) WHERE s.learner_key = %s AND t.role = 'TEACHER'",
        (learner.learner_key,),
    )
    return [(status, relevant) for status, relevant in rows]


def one_undelivered(env: LiveEnv, learner: Enrolment) -> Check:
    rows = teacher_rows(env, learner)
    return check(
        "final teacher turn is UNDELIVERED and not relevant",
        rows == [("UNDELIVERED", False)],
        str(rows),
    )


def reached(env: LiveEnv, node: str, learner: Enrolment) -> bool:
    return f"node={node} learner={learner.learner_key}" in env.log_text()


async def revoked_mid_turn() -> list[Check]:
    async with live_env("revoked") as env:
        a = await env.enrol("A")
        env.start_bot(extra_env={HOLD_SEND_ENV_VAR: HOLD_SECONDS})
        await wait_polling(env)
        env.fake.inject(a.telegram_user_id, "a one")
        await env.fake.wait_until(lambda: reached(env, "output_guard", a), 15)
        engine = make_engine(env.database_url)
        try:
            sessions: async_sessionmaker = make_sessions(engine)
            await revoke_identity(sessions, a.telegram_user_id)
        finally:
            await engine.dispose()
        await env.fake.wait_until(lambda: reached(env, "commit", a), 15)
        await asyncio.sleep(SETTLE_SECONDS)
        leaks = await telegram_id_leaks(env, [a.telegram_user_id])
        checks = [
            check("A receives no sendMessage", not env.fake.sent_to(a.telegram_user_id)),
            check(
                "send ran after the revocation",
                "no active identity for learner=" in env.log_text(),
            ),
            one_undelivered(env, a),
            check("A's inbox is empty", await inbox_length(env, a.learner_key) == 0),
            check("no Telegram ID leaked", not leaks, str(leaks)),
        ]
        return [*prefixed("revoked", checks), *env.unexpected_crashes()]


async def blocked_bot() -> list[Check]:
    async with live_env("blocked") as env:
        b = await env.enrol("B")
        c = await env.enrol("C")
        env.fake.block_chat(b.telegram_user_id)
        env.start_bot()
        await wait_polling(env)
        env.fake.inject(b.telegram_user_id, "b one")
        env.fake.inject(c.telegram_user_id, "c one")
        await env.fake.wait_until(
            lambda: reached(env, "commit", b) and reached(env, "commit", c), 15
        )
        await asyncio.sleep(SETTLE_SECONDS)
        runs = node_runs(env.log_text(), b.learner_key)
        log_text = env.log_text()
        checks = [
            check(
                "exactly one sendMessage to B, and no retry",
                len(env.fake.sent_to(b.telegram_user_id)) == 1,
                str(len(env.fake.sent_to(b.telegram_user_id))),
            ),
            one_undelivered(env, b),
            check(
                "B's turn ran once and the worker did not log a failure",
                len(runs) == 1
                and all(
                    nodes.count("teacher") == 1 and nodes.count("send") == 1
                    for nodes in runs.values()
                )
                and "turn failed" not in log_text,
                str(runs),
            ),
            check("B's inbox is empty", await inbox_length(env, b.learner_key) == 0),
            check(
                "control C: one sendMessage and a DELIVERED teacher turn",
                len(env.fake.sent_to(c.telegram_user_id)) == 1
                and turn_counts(env, c.learner_key).get(("TEACHER", "DELIVERED")) == 1
                and not turn_counts(env, c.learner_key).get(("TEACHER", "UNDELIVERED")),
                str(turn_counts(env, c.learner_key)),
            ),
        ]
        return [*prefixed("blocked", checks), *env.unexpected_crashes()]


async def blocked_then_crash_before_commit() -> list[Check]:
    async with live_env("crash") as env:
        d = await env.enrol("D")
        env.fake.block_chat(d.telegram_user_id)
        env.fake.inject(d.telegram_user_id, "d one", 1)
        first, second, _ = await crash_then_restart(env, "after_send:1")
        await env.fake.wait_until(lambda: reached(env, "commit", d), 15)
        await asyncio.sleep(SETTLE_SECONDS)
        second_log = second.log_path.read_text()
        runs = node_runs(second_log, d.learner_key)
        checks = [
            check("first process exited at after_send", first.exit_code() == CRASH_EXIT),
            check(
                "recovery resumed and ran only commit",
                f"decision=Resume learner={d.learner_key} update_id=1" in second_log
                and runs == {1: ["commit"]},
                str(runs),
            ),
            check(
                "one sendMessage in total, so send did not run again",
                len(env.fake.sent_to(d.telegram_user_id)) == 1,
            ),
            one_undelivered(env, d),
            check("D's inbox is empty", await inbox_length(env, d.learner_key) == 0),
        ]
        return [*prefixed("crash", checks), *env.unexpected_crashes()]


@scenario
async def undelivered() -> list[Check]:
    checks: list[Check] = []
    checks += await revoked_mid_turn()
    checks += await blocked_bot()
    checks += await blocked_then_crash_before_commit()
    return checks
