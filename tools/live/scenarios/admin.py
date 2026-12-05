import asyncio

from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS
from sidis.db.session import Role
from tools.live.checks import check, telegram_id_leaks
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario

ADMIN_TOKEN = "654321:ADMIN"
ADMIN_ID = SYNTHETIC_TELEGRAM_IDS.start + 31
OTHER_ID = SYNTHETIC_TELEGRAM_IDS.start + 32
LEARNER_MESSAGES = 10
SETTLE_SECONDS = 1.5
RUNTIME_ROLES = {Role.TUTOR, Role.COMMIT, Role.GATEWAY, Role.CHECKPOINT, Role.ADMIN}


def seed_escalations(env: LiveEnv, learner_key: str) -> None:
    for severity in ("IMMEDIATE", "DIGEST"):
        env.query(
            "INSERT INTO escalation_item (escalation_id, learner_key, source, severity, status) "
            "VALUES (gen_random_uuid(), %s, 'DISTRESS', %s, 'OPEN') RETURNING 1",
            (learner_key, severity),
        )


async def keep_messaging(env: LiveEnv, chat_id: int) -> int:
    """Send one message at a time and return how many were answered."""
    answered = 0
    for n in range(1, LEARNER_MESSAGES + 1):
        env.fake.inject(chat_id, f"message {n}")
        if await env.fake.wait_until(lambda n=n: len(env.fake.sent_to(chat_id)) >= n, 10):
            answered += 1
        await asyncio.sleep(0.15)
    return answered


@scenario
async def admin() -> list[Check]:
    async with live_env("admin") as env:
        learner = await env.enrol("L0")
        seed_escalations(env, learner.learner_key)
        admin_fake = env.fake.enable_admin(ADMIN_TOKEN)
        env.start_bot(
            extra_env={
                "ADMIN_TELEGRAM_BOT_TOKEN": ADMIN_TOKEN,
                "ADMIN_TELEGRAM_IDS": str(ADMIN_ID),
                "RATE_LIMIT_PER_MINUTE": "60",
            }
        )
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        await admin_fake.wait_until(lambda: admin_fake.calls_to("getUpdates"), 15)

        messaging = asyncio.create_task(keep_messaging(env, learner.telegram_user_id))
        admin_fake.inject(ADMIN_ID, "/status")
        await admin_fake.wait_until(lambda: len(admin_fake.sent_to(ADMIN_ID)) >= 1, 10)
        admin_fake.inject(ADMIN_ID, "/escalations")
        await admin_fake.wait_until(lambda: len(admin_fake.sent_to(ADMIN_ID)) >= 2, 10)
        admin_fake.inject(OTHER_ID, "/status")
        await asyncio.sleep(SETTLE_SECONDS)
        answered = await messaging
        users = {
            user
            for (user,) in env.query(
                "SELECT usename FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
            )
        }

        sent = [c.params["text"] for c in admin_fake.sent_to(ADMIN_ID)]
        status_text, escalations_text = (sent + ["", ""])[:2]
        key = learner.learner_key
        checks = [
            check(
                "admin: /status reports 2 open escalations",
                "open escalations: 2" in status_text,
                status_text,
            ),
            check(
                "admin: /escalations lists both items by key, severity and age",
                escalations_text.splitlines()[1:] == [f"{key} IMMEDIATE 0m", f"{key} DIGEST 0m"],
                escalations_text,
            ),
            check(
                "admin: the non-admin gets no outbound call",
                not [c for c in admin_fake.calls if c.chat_id == OTHER_ID],
            ),
            check(
                "admin: the learner got every reply while the admin bot polled",
                answered == LEARNER_MESSAGES
                and len(env.fake.sent_to(learner.telegram_user_id)) == LEARNER_MESSAGES,
                f"{answered}/{LEARNER_MESSAGES}",
            ),
            check(
                "admin: the admin token never reached the student bot's API",
                not env.fake.sent_to(ADMIN_ID) and not env.fake.sent_to(OTHER_ID),
            ),
            check(
                "admin: the non-admin refusal is a hashed log line",
                "admin bot ignored sender=" in env.log_text(),
            ),
        ]
        checks.append(
            check(
                "admin: the bot connects only as its runtime roles, the admin bot as sidis_admin",
                users == {role.value for role in RUNTIME_ROLES},
                str(sorted(users)),
            )
        )
        leaks = await telegram_id_leaks(env, [ADMIN_ID, OTHER_ID])
        checks.append(check("admin: no admin or other ID in the log, Redis or tables", not leaks))
        return [*checks, *env.unexpected_crashes()]
