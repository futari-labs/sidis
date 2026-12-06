import asyncio
from contextlib import suppress

from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS
from sidis.sentinel.stub import REVISE_MARKER
from sidis.teacher.stub import STUB_REPLY
from tools.live.checks import (
    FINAL_NODES,
    check,
    node_runs,
    review_rows,
    row_count,
    session_count,
    telegram_id_leaks,
    turn_counts,
    typing_precedes_each_send,
)
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario

SETTLE_SECONDS = 1.0
SAMPLE_SECONDS = 0.002


async def sample_redis(env: LiveEnv, seen: list[str]) -> None:
    """Collect Redis dumps taken while an inbox entry is present, before acks delete them."""
    while True:
        dump = await env.redis_dump()
        if f"{env.redis_prefix}inbox:" in dump:
            seen.append(dump)
        await asyncio.sleep(SAMPLE_SECONDS)


@scenario
async def slice_happy() -> list[Check]:
    async with live_env("happy") as env:
        a = await env.enrol("A")
        b = await env.enrol("B")
        outsider = SYNTHETIC_TELEGRAM_IDS.stop - 1
        env.start_bot()
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        inbox_dumps: list[str] = []
        sampler = asyncio.create_task(sample_redis(env, inbox_dumps))
        a1 = env.fake.inject(a.telegram_user_id, "a one")
        a2 = env.fake.inject(a.telegram_user_id, "a two")
        b1 = env.fake.inject(b.telegram_user_id, "b one")
        env.fake.inject(outsider, "let me in")
        await env.fake.wait_until(lambda: len(env.fake.sent_messages()) >= 3, 15)
        await asyncio.sleep(SETTLE_SECONDS)
        # Telegram never redelivers a confirmed update, so this stresses the seen key past what
        # the Bot API does. It stays because it is the only check that a replay is dropped after
        # its first run finished. The unconfirmed redelivery that really happens is slice_restart.
        env.fake.inject_raw(
            {
                "update_id": b1,
                "message": {
                    "message_id": b1,
                    "date": 0,
                    "chat": {"id": b.telegram_user_id, "type": "private"},
                    "from": {"id": b.telegram_user_id, "is_bot": False, "first_name": "S"},
                    "text": "b one",
                },
            }
        )
        await asyncio.sleep(SETTLE_SECONDS)
        sampler.cancel()
        with suppress(asyncio.CancelledError):
            await sampler

        sends = env.fake.sent_messages()
        a_id, b_id = a.telegram_user_id, b.telegram_user_id
        runs_a = node_runs(env.log_text(), a.learner_key)
        runs_b = node_runs(env.log_text(), b.learner_key)
        log_lines = env.log_text().splitlines()

        def index_of(node: str, learner: str, update_id: int) -> int:
            needle = f"node={node} learner={learner} update_id={update_id}"
            return next(i for i, line in enumerate(log_lines) if needle in line)

        checks = [
            check("exactly three sendMessage calls", len(sends) == 3, f"got {len(sends)}"),
            check(
                "two to A and one to B",
                len(env.fake.sent_to(a_id)) == 2 and len(env.fake.sent_to(b_id)) == 1,
            ),
            check(
                "each send preceded by sendChatAction for the same chat",
                all(typing_precedes_each_send(env.fake.calls, chat) for chat in (a_id, b_id)),
            ),
            check(
                "non-whitelisted chat receives no call",
                not [c for c in env.fake.calls if c.chat_id == outsider],
            ),
            check(
                "A replies follow A's messages in order",
                index_of("commit", a.learner_key, a1) < index_of("input_guard", a.learner_key, a2),
            ),
            check(
                "turn counts A",
                turn_counts(env, a.learner_key)
                == {("LEARNER", "DELIVERED"): 2, ("TEACHER", "DELIVERED"): 2},
                str(turn_counts(env, a.learner_key)),
            ),
            check(
                "turn counts B",
                turn_counts(env, b.learner_key)
                == {("LEARNER", "DELIVERED"): 1, ("TEACHER", "DELIVERED"): 1},
                str(turn_counts(env, b.learner_key)),
            ),
            check(
                "one session each",
                session_count(env, a.learner_key) == 1 and session_count(env, b.learner_key) == 1,
            ),
            check(
                "one revision-0 APPROVE review per turn",
                review_rows(env, a.learner_key) == [(0, "APPROVE")] * 2
                and review_rows(env, b.learner_key) == [(0, "APPROVE")],
            ),
            check(
                "every turn's stream ends output_guard, send, commit",
                all(nodes[-3:] == FINAL_NODES for nodes in [*runs_a.values(), *runs_b.values()])
                and len(runs_a) == 2
                and len(runs_b) == 1,
                f"A={runs_a} B={runs_b}",
            ),
            check(
                "duplicate update dropped by seen",
                f"dropped duplicate update_id={b1}" in env.log_text(),
            ),
            check(
                "reply text is the stub reply",
                all(c.params["text"] == STUB_REPLY for c in sends),
            ),
        ]
        inbox_text = "\n".join(inbox_dumps)
        redis_text = inbox_text + "\n" + await env.redis_dump()
        leaks = await telegram_id_leaks(env, [a_id, b_id, outsider], redis_text=redis_text)
        checks.append(
            check(
                "Redis was scanned while inbox entries were present",
                len(inbox_dumps) > 0 and any(t in inbox_text for t in ("a one", "a two", "b one")),
                f"{len(inbox_dumps)} samples",
            )
        )
        checks.append(
            check(
                "no Telegram ID outside identity schema, in logs, Redis or checkpoint blobs",
                not leaks,
                str(leaks),
            )
        )
        checks.extend(env.unexpected_crashes())
        return checks


@scenario
async def slice_revise() -> list[Check]:
    async with live_env("revise") as env:
        a = await env.enrol("A")
        env.start_bot()
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        env.fake.inject(a.telegram_user_id, f"please {REVISE_MARKER}")
        await env.fake.wait_until(lambda: env.fake.sent_messages(), 15)
        await asyncio.sleep(SETTLE_SECONDS)
        counts = turn_counts(env, a.learner_key)
        checks = [
            check("one sendMessage", len(env.fake.sent_messages()) == 1),
            check(
                "one REJECTED draft and one DELIVERED teacher turn",
                counts.get(("TEACHER", "REJECTED")) == 1
                and counts.get(("TEACHER", "DELIVERED")) == 1,
                str(counts),
            ),
            check(
                "reviews revision 0 REVISE then revision 1 APPROVE",
                review_rows(env, a.learner_key) == [(0, "REVISE"), (1, "APPROVE")],
                str(review_rows(env, a.learner_key)),
            ),
            check("one learner turn", row_count(env, "learner_turns", a.learner_key) == 1),
        ]
        checks.extend(env.unexpected_crashes())
        return checks
