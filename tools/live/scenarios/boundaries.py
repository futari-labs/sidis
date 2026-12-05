import asyncio

from sidis.db.session import Role
from tools.live.env import Check, live_env
from tools.live.registry import scenario
from tools.live.scenarios.crash import slice_crash_after_send, wait_polling
from tools.live.scenarios.slice import slice_happy

SETTLE_SECONDS = 1.0
PERMISSION_DENIED = "sqlstate=42501"
BOT_ROLES = {Role.TUTOR, Role.COMMIT, Role.GATEWAY, Role.CHECKPOINT}


def prefixed(label: str, checks: list[Check]) -> list[Check]:
    return [Check(f"{label}: {c.name}", c.ok, c.detail) for c in checks]


@scenario
async def boundaries() -> list[Check]:
    """The slice scenarios pass on split roles, and a write from `load_state` is refused."""
    happy = prefixed("slice_happy", await slice_happy())
    crash = prefixed("slice_crash_after_send", await slice_crash_after_send())
    async with live_env("write-probe") as env:
        a = await env.enrol("A")
        env.start_bot(extra_env={"TEST_LOAD_STATE_WRITE": "true"})
        await wait_polling(env)
        users = {
            user
            for (user,) in env.query(
                "SELECT usename FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
            )
        }
        env.fake.inject(a.telegram_user_id, "a one")
        await env.fake.wait_until(lambda: PERMISSION_DENIED in env.log_text(), 15)
        await asyncio.sleep(SETTLE_SECONDS)
        turns = env.query("SELECT count(*) FROM conversation_turn")[0][0]
        probe = [
            Check(
                "the bot connects only as its four roles",
                users == {role.value for role in BOT_ROLES},
                str(sorted(users)),
            ),
            Check(
                "the bot log shows a Postgres permission error from load_state",
                PERMISSION_DENIED in env.log_text() and "turn failed" in env.log_text(),
                "no sqlstate=42501 in the log",
            ),
            Check("conversation_turn gained no row", turns == 0, f"{turns} rows"),
            Check("no reply was sent", not env.fake.sent_messages()),
            *env.unexpected_crashes(),
        ]
    return [*happy, *crash, *probe]
