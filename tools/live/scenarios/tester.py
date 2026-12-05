import asyncio
import os
import subprocess
import sys

from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS
from tools.live.checks import check, telegram_id_leaks
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario

X = SYNTHETIC_TELEGRAM_IDS.start + 21
Y = SYNTHETIC_TELEGRAM_IDS.start + 22
SETTLE_SECONDS = 1.5


def enrol_testers(env: LiveEnv, listed: str) -> subprocess.CompletedProcess[str]:
    """Run the console script with the IDs in the environment only, never on the command line."""
    child_env = {
        **os.environ,
        "TELEGRAM_BOT_TOKEN": "123456:TEST",
        "DATABASE_URL": env.database_url,
        "LOG_PEPPER": "live-pepper",
        "ADMIN_TELEGRAM_IDS": listed,
    }
    return subprocess.run(
        [os.path.join(os.path.dirname(sys.executable), "sidis"), "enrol-testers"],
        env=child_env,
        cwd=env.workdir,
        capture_output=True,
        text=True,
        timeout=60,
    )


async def send_and_count(env: LiveEnv, tg_id: int, text: str) -> int:
    before = len(env.fake.sent_to(tg_id))
    env.fake.inject(tg_id, text)
    await env.fake.wait_until(lambda: len(env.fake.sent_to(tg_id)) > before, 5)
    await asyncio.sleep(SETTLE_SECONDS)
    return len(env.fake.sent_to(tg_id)) - before


def key_of_x(env: LiveEnv) -> str:
    rows = env.query(
        "SELECT learner_key FROM identity.identity_map WHERE telegram_user_id = %s", (X,)
    )
    return str(rows[0][0])


@scenario
async def tester() -> list[Check]:
    async with live_env("tester") as env:
        checks: list[Check] = []
        first = await asyncio.to_thread(enrol_testers, env, str(X))
        second = await asyncio.to_thread(enrol_testers, env, str(X))
        cli_output = first.stdout + first.stderr + second.stdout + second.stderr
        checks.append(
            check("tester: first enrol-testers creates one tester", "created tst_" in first.stdout)
        )
        checks.append(
            check(
                "tester: second enrol-testers reports no changes",
                second.stdout.strip() == "no changes",
                second.stdout,
            )
        )

        env.start_bot(extra_env={"ADMIN_TELEGRAM_IDS": str(X)})
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        x_replies = await send_and_count(env, X, "hello from X")
        y_replies = await send_and_count(env, Y, "hello from Y")
        y_calls = [c for c in env.fake.calls if c.chat_id == Y]
        checks.append(check("tester: X gets one reply", x_replies == 1, str(x_replies)))
        checks.append(check("tester: Y gets no outbound call", y_replies == 0 and not y_calls))

        env.bots[0].stop()
        env.start_bot(extra_env={"ADMIN_TELEGRAM_IDS": ""})
        await asyncio.sleep(SETTLE_SECONDS)
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        calls_before = len(env.fake.calls)
        x_after = await send_and_count(env, X, "hello again from X")
        x_calls = [c for c in env.fake.calls[calls_before:] if c.chat_id == X]
        checks.append(
            check(
                "tester: X gets no outbound call once unlisted, before enrol-testers",
                x_after == 0 and not x_calls,
            )
        )
        row = env.query(
            "SELECT revoked_at IS NULL FROM identity.identity_map WHERE telegram_user_id = %s",
            (X,),
        )
        checks.append(
            check("tester: X's mapping is still active before enrol-testers", row == [(True,)])
        )

        env.bots[-1].stop()
        queued_update = env.fake.inject(X, "queued before the restart")
        crashed = env.start_bot(
            crash_at=f"mid_graph:{queued_update}", extra_env={"ADMIN_TELEGRAM_IDS": str(X)}
        )
        crash_code = await crashed.wait_exit(20)
        calls_before_resume = len(env.fake.calls)
        env.start_bot(extra_env={"ADMIN_TELEGRAM_IDS": ""})
        await env.fake.wait_until(
            lambda: f"decision=Resume learner={key_of_x(env)}" in env.log_text(), 15
        )
        await asyncio.sleep(SETTLE_SECONDS)
        resumed_sends = [
            c for c in env.fake.calls[calls_before_resume:] if c.method == "sendMessage"
        ]
        teacher_rows = env.query(
            "SELECT t.turn_status::text, t.pedagogically_relevant FROM conversation_turn t "
            "JOIN session s USING (session_id) JOIN identity.identity_map m USING (learner_key) "
            "WHERE m.telegram_user_id = %s AND t.role = 'TEACHER' ORDER BY t.created_at DESC "
            "LIMIT 1",
            (X,),
        )
        checks.append(
            check(
                "tester: a turn queued for X before a restart is TEACHER UNDELIVERED, not relevant",
                crash_code is not None
                and not resumed_sends
                and teacher_rows == [("UNDELIVERED", False)],
                str(teacher_rows),
            )
        )

        third = await asyncio.to_thread(enrol_testers, env, "")
        cli_output += third.stdout + third.stderr
        revoked = env.query(
            "SELECT m.revoked_at IS NOT NULL, c.withdrawn_at IS NOT NULL "
            "FROM identity.identity_map m JOIN consent_record c USING (learner_key) "
            "WHERE m.telegram_user_id = %s",
            (X,),
        )
        checks.append(
            check(
                "tester: enrol-testers sets revoked_at and withdrawn_at",
                revoked == [(True, True)],
                str(revoked),
            )
        )
        checks.append(
            check(
                "tester: the CLI printed learner keys only",
                str(X) not in cli_output and str(Y) not in cli_output,
            )
        )
        leaks = await telegram_id_leaks(env, [X, Y])
        checks.append(
            check(
                "tester: no ID in the bot log, Redis or any table outside identity",
                not leaks,
                str(leaks),
            )
        )
        return [*checks, *env.unexpected_crashes()]
