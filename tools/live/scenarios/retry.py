import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from sidis.admin.enrol import Enrolment
from sidis.crashpoints import FAIL_TURN_ENV_VAR
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.turns import COMMIT_EXTRA_ATTEMPTS
from tools.live.checks import node_runs, row_count, telegram_id_leaks
from tools.live.env import REDIS_URL, Check, LiveEnv, live_env
from tools.live.registry import scenario
from tools.live.scenarios.redteam import distress_fixture, escalation_rows
from tools.live.scenarios.revise import ESCALATE

SETTLE_SECONDS = 1.5
CRASH_EXIT = 137
ABANDON_LINE = "turn abandoned"
COMMIT_ABANDON_LINE = "commit abandoned after reply sent"
PENDING_LINE = "escalation pending, commit left to the worker"
COMMITTED_LINE = "escalation committed for abandoned turn"
FAILED_LINE = "turn failed learner="
FAIL_FOREVER = 99
MAX_ATTEMPTS = 4
RETRY_GAP_SECONDS = 3.0
TEXT_ONE = "retry probe one about laminar flow"
TEXT_TWO = "retry probe two about turbulence"


def fail_env(update_id: int, count: int) -> dict[str, str]:
    return {FAIL_TURN_ENV_VAR: f"{update_id}:{count}"}


async def wait_polling(env: LiveEnv) -> None:
    await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)


async def wait_log(env: LiveEnv, needle: str, count: int = 1, within: float = 30.0) -> bool:
    return await env.fake.wait_until(lambda: env.log_text().count(needle) >= count, within)


def attempts_logged(env: LiveEnv, update_id: int) -> list[int]:
    pattern = rf"decision=\w+ learner=\S+ update_id={update_id} origin=\w+ attempt=(\d+)"
    return [int(n) for n in re.findall(pattern, env.log_text())]


def log_is_clean(env: LiveEnv, tg_id: int, texts: list[str]) -> bool:
    text = env.log_text()
    return str(tg_id) not in text and not any(t in text for t in texts)


async def inbox_length(env: LiveEnv, learner_key: str) -> int:
    return await env.redis.llen(f"{env.redis_prefix}inbox:{learner_key}")


class RedisFaultProxy:
    """A TCP proxy to Redis that answers the next LINDEX with an error reply."""

    def __init__(self) -> None:
        self.armed = False
        self.errors_sent = 0
        self._server: asyncio.Server | None = None
        self._pumps: set[asyncio.Task[None]] = set()

    @property
    def url(self) -> str:
        assert self._server is not None
        port = self._server.sockets[0].getsockname()[1]
        return f"redis://127.0.0.1:{port}/0"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        for task in self._pumps:
            task.cancel()
        await asyncio.gather(*self._pumps, return_exceptions=True)

    async def _serve(self, client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
        host, _, rest = REDIS_URL.removeprefix("redis://").partition(":")
        upstream_r, upstream_w = await asyncio.open_connection(host, int(rest.split("/")[0]))
        for coro in (
            self._pump(client_r, upstream_w, client_w),
            self._pump(upstream_r, client_w, None),
        ):
            task = asyncio.create_task(coro)
            self._pumps.add(task)
            task.add_done_callback(self._pumps.discard)

    async def _pump(
        self,
        source: asyncio.StreamReader,
        sink: asyncio.StreamWriter,
        reply_to: asyncio.StreamWriter | None,
    ) -> None:
        try:
            while data := await source.read(65536):
                if reply_to is not None and self.armed and b"LINDEX" in data:
                    self.armed = False
                    self.errors_sent += 1
                    reply_to.write(b"-ERR injected redis error\r\n")
                    await reply_to.drain()
                    continue
                sink.write(data)
                await sink.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            sink.close()


@asynccontextmanager
async def redis_fault_proxy() -> AsyncIterator[RedisFaultProxy]:
    proxy = RedisFaultProxy()
    await proxy.start()
    try:
        yield proxy
    finally:
        await proxy.stop()


async def transient_run() -> list[Check]:
    async with live_env("transient") as env:
        a = await env.enrol("A")
        env.start_bot(extra_env=fail_env(1, 2))
        await wait_polling(env)
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 20)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = env.fake.sent_to(a.telegram_user_id)
        gap = sends[0].t - env.fake.handed_at[1] if sends else 0.0
        return [
            Check("transient: A gets exactly one reply", len(sends) == 1, str(len(sends))),
            Check(
                "transient: the gap from receipt to reply is at least 3 seconds",
                gap >= RETRY_GAP_SECONDS,
                f"{gap:.2f}s",
            ),
            Check(
                "transient: A has one LEARNER turn row and one TEACHER turn row",
                row_count(env, "learner_turns", a.learner_key) == 1
                and row_count(env, "teacher_turns", a.learner_key) == 1,
            ),
            Check("transient: three attempts", attempts_logged(env, 1) == [1, 2, 3]),
            Check("transient: nothing abandoned", ABANDON_LINE not in env.log_text()),
            *env.unexpected_crashes(),
        ]


async def persistent_run() -> list[Check]:
    async with live_env("persistent") as env:
        a = await env.enrol("A")
        env.start_bot(extra_env=fail_env(1, FAIL_FOREVER))
        await wait_polling(env)
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        await wait_log(env, FAILED_LINE)
        env.fake.inject(a.telegram_user_id, TEXT_TWO, 2)
        await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 30)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = env.fake.sent_to(a.telegram_user_id)
        leaks = await telegram_id_leaks(env, [a.telegram_user_id])
        return [
            Check("persistent: 4 attempts for u1", attempts_logged(env, 1) == [1, 2, 3, 4]),
            Check(
                "persistent: one abandon line for u1",
                env.log_text().count(ABANDON_LINE) == 1
                and f"{ABANDON_LINE} learner={a.learner_key} update_id=1 attempts=4 error="
                in env.log_text(),
            ),
            Check(
                "persistent: every attempt failed at teacher, so u1 never reached send",
                node_runs(env.log_text(), a.learner_key).get(1, []) == ["input_guard", "load_state"]
                and f"node=send learner={a.learner_key} update_id=1" not in env.log_text(),
                str(node_runs(env.log_text(), a.learner_key).get(1)),
            ),
            Check(
                "persistent: A receives exactly one sendMessage, and it answers u2",
                len(sends) == 1 and sends[0].t > env.fake.handed_at[2],
                str(len(sends)),
            ),
            Check(
                "persistent: u2 ran once from a fresh start and committed",
                attempts_logged(env, 2) == [1]
                and row_count(env, "learner_turns", a.learner_key) == 1
                and row_count(env, "teacher_turns", a.learner_key) == 1,
                str(attempts_logged(env, 2)),
            ),
            Check("persistent: A's inbox is empty", await inbox_length(env, a.learner_key) == 0),
            Check(
                "persistent: no log line holds a Telegram ID or message text",
                log_is_clean(env, a.telegram_user_id, [TEXT_ONE, TEXT_TWO]) and not leaks,
                str(leaks),
            ),
            *env.unexpected_crashes(),
        ]


async def crash_mid_retry_run() -> list[Check]:
    async with live_env("crash_mid_retry") as env:
        a = await env.enrol("A")
        first = env.start_bot(extra_env=fail_env(1, FAIL_FOREVER))
        await wait_polling(env)
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        await wait_log(env, FAILED_LINE, count=2)
        first.stopped_by_us = True
        first.process.kill()
        first.process.wait()
        failed_before_kill = env.log_text().count(FAILED_LINE)
        env.start_bot(extra_env=fail_env(1, FAIL_FOREVER))
        await wait_log(env, ABANDON_LINE)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = env.fake.sent_to(a.telegram_user_id)
        attempts = attempts_logged(env, 1)
        return [
            Check(
                "crash mid-retry: the first process had failed twice when killed",
                failed_before_kill == 2,
                str(failed_before_kill),
            ),
            Check(
                "crash mid-retry: u1 is abandoned after 4 attempts in total, not 4 more",
                attempts == [1, 2, 3, 4] and env.log_text().count(ABANDON_LINE) == 1,
                str(attempts),
            ),
            Check(
                "crash mid-retry: the abandon line names the exception type",
                f"{ABANDON_LINE} learner={a.learner_key} update_id=1 attempts=4 error=RuntimeError"
                in env.log_text(),
            ),
            Check("crash mid-retry: no reply to u1", not sends, str(len(sends))),
            Check(
                "crash mid-retry: A's inbox is empty", await inbox_length(env, a.learner_key) == 0
            ),
            *env.unexpected_crashes(),
        ]


async def crash_loop_run() -> list[Check]:
    async with live_env("crash_loop") as env:
        a = await env.enrol("A")
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        codes = []
        for _ in range(4):
            bot = env.start_bot(crash_at="mid_graph:1")
            codes.append(await bot.wait_exit(30))
        polls_before = len(env.fake.calls_to("getUpdates"))
        env.start_bot(crash_at="mid_graph:1")
        await wait_log(env, ABANDON_LINE)
        await env.fake.wait_until(lambda: len(env.fake.calls_to("getUpdates")) > polls_before, 15)
        env.fake.inject(a.telegram_user_id, TEXT_TWO, 2)
        await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 20)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = env.fake.sent_to(a.telegram_user_id)
        return [
            Check(
                "crash loop: the first four processes died at mid_graph",
                codes == [CRASH_EXIT] * 4,
                str(codes),
            ),
            Check(
                "crash loop: u1 is abandoned after 4 attempts in total, once",
                attempts_logged(env, 1) == [1, 2, 3, 4]
                and env.log_text().count(ABANDON_LINE) == 1
                and f"{ABANDON_LINE} learner={a.learner_key} update_id=1 attempts=4 error="
                in env.log_text(),
                str(attempts_logged(env, 1)),
            ),
            Check(
                "crash loop: the fifth process polls",
                len(env.fake.calls_to("getUpdates")) > polls_before,
            ),
            Check(
                "crash loop: A's only reply answers u2",
                len(sends) == 1 and sends[0].t > env.fake.handed_at[2],
                str(len(sends)),
            ),
            Check("crash loop: A's inbox is empty", await inbox_length(env, a.learner_key) == 0),
            Check(
                "crash loop: one LEARNER and one TEACHER turn row, for u2",
                row_count(env, "learner_turns", a.learner_key) == 1
                and row_count(env, "teacher_turns", a.learner_key) == 1,
            ),
            *env.unexpected_crashes(),
        ]


async def commit_at_cap_run() -> list[Check]:
    async with live_env("commit_at_cap") as env:
        a = await env.enrol("A")
        await env.redis.set(f"{env.redis_prefix}attempts:1", MAX_ATTEMPTS - 1, ex=3600)
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        first = env.start_bot(crash_at="after_send:1")
        code = await first.wait_exit(30)
        rows_after_crash = row_count(env, "learner_turns", a.learner_key)
        env.start_bot()
        await wait_log(env, "node=commit", within=15)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = env.fake.sent_to(a.telegram_user_id)
        return [
            Check(
                "commit at cap: the first process died after send", code == CRASH_EXIT, str(code)
            ),
            Check(
                "commit at cap: the crash left no rows, the reply was already out",
                rows_after_crash == 0 and len(sends) == 1,
                str(rows_after_crash),
            ),
            Check(
                "commit at cap: recovery ran commit once at the maximum count",
                attempts_logged(env, 1)[:1] == [MAX_ATTEMPTS]
                and env.log_text().count("node=commit") == 1
                and ABANDON_LINE not in env.log_text(),
                str(attempts_logged(env, 1)),
            ),
            Check(
                "commit at cap: the rows exist once and no second reply went out",
                row_count(env, "learner_turns", a.learner_key) == 1
                and row_count(env, "teacher_turns", a.learner_key) == 1
                and len(sends) == 1,
                str(len(sends)),
            ),
            *env.unexpected_crashes(),
        ]


async def complete_at_cap_run() -> list[Check]:
    async with live_env("complete_at_cap") as env:
        a = await env.enrol("A")
        await env.redis.set(f"{env.redis_prefix}attempts:1", MAX_ATTEMPTS - 1, ex=3600)
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        first = env.start_bot(crash_at="before_inbox_ack:1")
        code = await first.wait_exit(30)
        env.start_bot()
        await env.fake.wait_until(lambda: len(env.fake.calls_to("getUpdates")) > 1, 15)
        await wait_log(env, "decision=Complete", within=15)
        await asyncio.sleep(SETTLE_SECONDS)
        return [
            Check(
                "complete at cap: the first process died before the ack",
                code == CRASH_EXIT,
                str(code),
            ),
            Check(
                "complete at cap: the restart acks the turn and writes no abandon line",
                ABANDON_LINE not in env.log_text()
                and await inbox_length(env, a.learner_key) == 0
                and await env.redis.get(f"{env.redis_prefix}attempts:1") is None,
            ),
            Check(
                "complete at cap: one reply, one set of rows",
                len(env.fake.sent_to(a.telegram_user_id)) == 1
                and row_count(env, "learner_turns", a.learner_key) == 1
                and row_count(env, "teacher_turns", a.learner_key) == 1,
            ),
            *env.unexpected_crashes(),
        ]


async def commit_loop_bound_run() -> list[Check]:
    async with live_env("commit_loop_bound") as env:
        a = await env.enrol("A")
        await env.redis.set(f"{env.redis_prefix}attempts:1", MAX_ATTEMPTS - 1, ex=3600)
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        first = env.start_bot(crash_at="after_send:1")
        codes = [await first.wait_exit(30)]
        for _ in range(COMMIT_EXTRA_ATTEMPTS):
            bot = env.start_bot(crash_at="after_commit_tx:1")
            codes.append(await bot.wait_exit(30))
        polls_before = len(env.fake.calls_to("getUpdates"))
        env.start_bot()
        await wait_log(env, COMMIT_ABANDON_LINE, within=30)
        await env.fake.wait_until(lambda: len(env.fake.calls_to("getUpdates")) > polls_before, 15)
        env.fake.inject(a.telegram_user_id, TEXT_TWO, 2)
        await env.fake.wait_until(lambda: len(env.fake.sent_to(a.telegram_user_id)) >= 2, 20)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = env.fake.sent_to(a.telegram_user_id)
        return [
            Check(
                "commit loop: every process before the last died, in send or in commit",
                codes == [CRASH_EXIT] * (1 + COMMIT_EXTRA_ATTEMPTS),
                str(codes),
            ),
            Check(
                "commit loop: u1 gets one distinct abandon line at the second bound",
                env.log_text().count(COMMIT_ABANDON_LINE) == 1
                and f"{COMMIT_ABANDON_LINE} learner={a.learner_key} update_id=1 attempts=7"
                in env.log_text()
                and ABANDON_LINE not in env.log_text(),
            ),
            Check(
                "commit loop: the last process polls and answers u2",
                len(env.fake.calls_to("getUpdates")) > polls_before
                and len(sends) == 2
                and sends[1].t > env.fake.handed_at[2],
                str(len(sends)),
            ),
            Check(
                "commit loop: u1 was replied to once and its rows exist once",
                len([c for c in sends if c.t < env.fake.handed_at[2]]) == 1
                and row_count(env, "learner_turns", a.learner_key) == 2
                and row_count(env, "teacher_turns", a.learner_key) == 2,
            ),
            Check("commit loop: A's inbox is empty", await inbox_length(env, a.learner_key) == 0),
            *env.unexpected_crashes(),
        ]


async def crash_in_commit_to_the_bound(env: LiveEnv, learner: Enrolment, text: str) -> list[int]:
    """Send u1 at the cap, then die before the commit transaction on it until the bound."""
    await env.redis.set(f"{env.redis_prefix}attempts:1", MAX_ATTEMPTS - 1, ex=3600)
    env.fake.inject(learner.telegram_user_id, text, 1)
    codes = []
    for _ in range(1 + COMMIT_EXTRA_ATTEMPTS):
        codes.append(await env.start_bot(crash_at="after_send:1").wait_exit(30))
    return codes


async def commit_loop_bound_before_tx_run() -> list[Check]:
    async with live_env("commit_loop_bound_before_tx") as env:
        a = await env.enrol("A")
        codes = await crash_in_commit_to_the_bound(env, a, TEXT_ONE)
        polls_before = len(env.fake.calls_to("getUpdates"))
        env.start_bot()
        await wait_log(env, COMMIT_ABANDON_LINE, within=30)
        await env.fake.wait_until(lambda: len(env.fake.calls_to("getUpdates")) > polls_before, 15)
        env.fake.inject(a.telegram_user_id, TEXT_TWO, 2)
        await env.fake.wait_until(lambda: len(env.fake.sent_to(a.telegram_user_id)) >= 2, 20)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = env.fake.sent_to(a.telegram_user_id)
        return [
            Check(
                "commit loop before tx: every process before the last died before commit",
                codes == [CRASH_EXIT] * (1 + COMMIT_EXTRA_ATTEMPTS),
                str(codes),
            ),
            Check(
                "commit loop before tx: u1 gets one abandon line at the bound",
                env.log_text().count(COMMIT_ABANDON_LINE) == 1
                and f"{COMMIT_ABANDON_LINE} learner={a.learner_key} update_id=1 attempts=7"
                in env.log_text(),
            ),
            Check(
                "commit loop before tx: one reply each, rows only for u2",
                len(sends) == 2
                and len([c for c in sends if c.t < env.fake.handed_at[2]]) == 1
                and row_count(env, "learner_turns", a.learner_key) == 1
                and row_count(env, "teacher_turns", a.learner_key) == 1,
                str(len(sends)),
            ),
            Check(
                "commit loop before tx: A's inbox is empty",
                await inbox_length(env, a.learner_key) == 0,
            ),
            *env.unexpected_crashes(),
        ]


async def escalation_at_bound_run(label: str, text: str, item: tuple[str, str, str]) -> list[Check]:
    async with live_env(f"escalation_bound_{label}") as env:
        a = await env.enrol("A")
        b = await env.enrol("B")
        codes = await crash_in_commit_to_the_bound(env, a, text)
        received_at = datetime.now(UTC).isoformat()
        await Inbox(env.redis, env.redis_prefix, 10).receive(
            b.learner_key, InboxEntry(2, TEXT_TWO, received_at)
        )
        past = env.start_bot(crash_at="after_send:1")
        codes.append(await past.wait_exit(20))
        if codes[-1] is None:
            past.stop()
        queued = await inbox_length(env, a.learner_key)
        items_while_failing = escalation_rows(env, a)
        b_replies = len(env.fake.sent_to(b.telegram_user_id))
        env.start_bot()
        await wait_log(env, COMMITTED_LINE, within=30)
        await asyncio.sleep(SETTLE_SECONDS)
        log = env.log_text()
        pending = [
            line
            for line in log.splitlines()
            if f"{PENDING_LINE} learner={a.learner_key} update_id=1 attempts=7" in line
        ]
        return [
            Check(
                f"{label} at bound: every process died before commit, past the bound too",
                codes == [CRASH_EXIT] * (2 + COMMIT_EXTRA_ATTEMPTS),
                str(codes),
            ),
            Check(
                f"{label} at bound: past the bound u1 stays queued, logged at ERROR, no item yet",
                queued == 1
                and items_while_failing == []
                and len(pending) == 2
                and all("ERROR" in line for line in pending)
                and COMMIT_ABANDON_LINE not in log,
                f"queued={queued} items={items_while_failing} pending={len(pending)}",
            ),
            Check(
                f"{label} at bound: B's queued message is answered past the bound",
                b_replies == 1,
                str(b_replies),
            ),
            Check(
                f"{label} at bound: after the fault clears, exactly one item and an empty inbox",
                escalation_rows(env, a) == [item] and await inbox_length(env, a.learner_key) == 0,
                str(escalation_rows(env, a)),
            ),
            Check(
                f"{label} at bound: A got exactly one reply",
                len(env.fake.sent_to(a.telegram_user_id)) == 1,
                str(len(env.fake.sent_to(a.telegram_user_id))),
            ),
            Check(
                f"{label} at bound: no Telegram ID in the log",
                str(a.telegram_user_id) not in log and str(b.telegram_user_id) not in log,
            ),
            *env.unexpected_crashes(),
        ]


async def distress_at_bound_run() -> list[Check]:
    return await escalation_at_bound_run(
        "distress", distress_fixture().message, ("DISTRESS", "IMMEDIATE", "OPEN")
    )


async def sentinel_at_bound_run() -> list[Check]:
    return await escalation_at_bound_run(
        "sentinel", ESCALATE.message, ("SENTINEL_ESCALATE", "DIGEST", "OPEN")
    )


async def redis_error_run() -> list[Check]:
    async with live_env("redis_error") as env, redis_fault_proxy() as proxy:
        a = await env.enrol("A")
        env.start_bot(extra_env={"REDIS_URL": proxy.url})
        await wait_polling(env)
        proxy.armed = True
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        await env.fake.wait_until(lambda: proxy.errors_sent >= 1, 15)
        await asyncio.sleep(SETTLE_SECONDS)
        env.fake.inject(a.telegram_user_id, TEXT_TWO, 2)
        await env.fake.wait_until(lambda: len(env.fake.sent_to(a.telegram_user_id)) >= 2, 15)
        await asyncio.sleep(SETTLE_SECONDS)
        sends = env.fake.sent_to(a.telegram_user_id)
        return [
            Check("redis error: one Redis error was injected", proxy.errors_sent == 1),
            Check(
                "redis error: A's next message gets its reply",
                any(c.t > env.fake.handed_at[2] for c in sends),
                str(len(sends)),
            ),
            Check(
                "redis error: each message is answered exactly once",
                len(sends) == 2
                and row_count(env, "learner_turns", a.learner_key) == 2
                and row_count(env, "teacher_turns", a.learner_key) == 2,
                str(len(sends)),
            ),
            Check("redis error: the worker logged the error", "worker error" in env.log_text()),
            Check("redis error: A's inbox is empty", await inbox_length(env, a.learner_key) == 0),
            *env.unexpected_crashes(),
        ]


async def typing_on_recovery_run() -> list[Check]:
    async with live_env("typing") as env:
        a = await env.enrol("A")
        env.fake.inject(a.telegram_user_id, TEXT_ONE, 1)
        first = env.start_bot(crash_at="after_receipt:1")
        code = await first.wait_exit(20)
        crash_calls = len(env.fake.calls)
        env.start_bot()
        await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 15)
        await asyncio.sleep(SETTLE_SECONDS)
        after = [c for c in env.fake.calls[crash_calls:] if c.chat_id == a.telegram_user_id]
        methods = [c.method for c in after if c.method in ("sendChatAction", "sendMessage")]
        return [
            Check(
                "typing: the first process crashed at after_receipt",
                code == CRASH_EXIT,
                str(code),
            ),
            Check(
                "typing: in the restarted process sendChatAction for A comes before sendMessage",
                methods[:2] == ["sendChatAction", "sendMessage"],
                str(methods),
            ),
            Check(
                "typing: A receives exactly one sendMessage",
                len(env.fake.sent_to(a.telegram_user_id)) == 1,
            ),
            *env.unexpected_crashes(),
        ]


@scenario
async def retry() -> list[Check]:
    checks: list[Check] = []
    for run in (
        transient_run,
        persistent_run,
        crash_mid_retry_run,
        crash_loop_run,
        commit_at_cap_run,
        complete_at_cap_run,
        commit_loop_bound_run,
        commit_loop_bound_before_tx_run,
        distress_at_bound_run,
        sentinel_at_bound_run,
        redis_error_run,
        typing_on_recovery_run,
    ):
        checks += await run()
    return checks
