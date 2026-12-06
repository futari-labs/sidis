import asyncio
import logging
from collections.abc import Awaitable, Callable

import pytest
import redis.asyncio as aioredis
from sqlalchemy import func, select

from sidis import crashpoints
from sidis.admin.enrol import enrol_synthetic
from sidis.crashpoints import ENV_VAR as CRASH_ENV_VAR
from sidis.crashpoints import FAIL_TURN_ENV_VAR, turn_fault
from sidis.db.models import ConversationTurn, EscalationSource
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.recovery import Complete, Resume, Start, ThreadView, reply_pending
from sidis.gateway.turns import COMMIT_EXTRA_ATTEMPTS, TurnRunner
from sidis.gateway.workers import Workers
from sidis.guards.markers import DISTRESS_MARKER
from sidis.sentinel.stub import verdicts_marker
from tests.conftest import REDIS_PREFIX
from tests.gateway.test_abandon import escalations
from tests.gateway.test_failure_logging import SECRET_TEXT
from tests.graph.conftest import Harness, harness  # noqa: F401

REAL_SLEEP = asyncio.sleep
FAST = (0.0, 0.0, 0.0)
TEXT_ENTRY = "2026-01-01T00:00:00+00:00"


def entry(update_id: int, text: str = "hi") -> InboxEntry:
    return InboxEntry(update_id, text, TEXT_ENTRY)


async def until(condition: Callable[[], Awaitable[bool]], seconds: float = 5.0) -> None:
    async with asyncio.timeout(seconds):
        while not await condition():  # noqa: ASYNC110
            await REAL_SLEEP(0.01)


class Turns:
    """A run_turn that raises for the first `failures` calls on each update, then acks."""

    def __init__(self, inbox: Inbox, failures: int) -> None:
        self.inbox = inbox
        self.failures = failures
        self.calls: list[int] = []

    async def __call__(self, learner_key: str, item: InboxEntry) -> None:
        self.calls.append(item.update_id)
        if self.calls.count(item.update_id) <= self.failures:
            raise RuntimeError("injected failure")
        await self.inbox.ack(learner_key, item.update_id)


async def inbox_empty(inbox: Inbox) -> bool:
    return await inbox.learners() == []


@pytest.mark.parametrize(
    ("failures", "calls", "abandoned"),
    [(0, 1, False), (1, 2, False), (2, 3, False), (3, 4, False), (4, 4, True), (99, 4, True)],
    ids=["ok-1", "ok-2", "ok-3", "ok-4", "fail-all-4", "always-fails"],
)
async def test_retry_policy_table(
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
    failures: int,
    calls: int,
    abandoned: bool,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    turns = Turns(inbox, failures)
    workers = Workers(inbox, turns, 1, FAST)
    await inbox.receive("syn_a", entry(1, SECRET_TEXT))
    caplog.set_level(logging.INFO)
    try:
        workers.notify("syn_a")
        await until(lambda: inbox_empty(inbox))
    finally:
        await workers.close()
    assert len(turns.calls) == calls
    lines = [r.getMessage() for r in caplog.records if "turn abandoned" in r.getMessage()]
    assert len(lines) == (1 if abandoned else 0)
    if abandoned:
        assert lines[0] == (
            "turn abandoned learner=syn_a update_id=1 attempts=4 error=RuntimeError"
        )
    formatted = "\n".join(logging.Formatter().format(r) for r in caplog.records)
    assert SECRET_TEXT not in formatted
    assert await inbox.attempts(1) == 0


async def test_backoff_delays_come_from_the_config_values(
    redis_client: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    sleeps: list[float] = []

    async def record(delay: float) -> None:
        sleeps.append(delay)
        await REAL_SLEEP(0)

    monkeypatch.setattr("sidis.gateway.workers.asyncio.sleep", record)
    workers = Workers(inbox, Turns(inbox, 99), 1, (1.0, 2.0, 4.0))
    await inbox.receive("syn_a", entry(1))
    try:
        workers.notify("syn_a")
        await until(lambda: inbox_empty(inbox))
    finally:
        await workers.close()
    assert sleeps == [1.0, 2.0, 4.0]


async def test_attempt_count_survives_a_restart(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    await inbox.receive("syn_a", entry(1))
    await inbox.begin_attempt(1)
    await inbox.begin_attempt(1)
    assert 0 < await redis_client.ttl(f"{REDIS_PREFIX}attempts:1") <= 24 * 3600
    restarted = Inbox(redis_client, REDIS_PREFIX, 10)
    turns = Turns(restarted, 99)
    workers = Workers(restarted, turns, 1, FAST)
    try:
        workers.notify("syn_a")
        await until(lambda: inbox_empty(restarted))
    finally:
        await workers.close()
    assert len(turns.calls) == 2


async def test_later_messages_wait_behind_a_retrying_turn(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    turns = Turns(inbox, 0)
    original = turns.__call__

    async def first_fails_twice(learner_key: str, item: InboxEntry) -> None:
        if item.update_id == 1 and turns.calls.count(1) < 2:
            turns.calls.append(1)
            raise RuntimeError("transient")
        await original(learner_key, item)

    workers = Workers(inbox, first_fails_twice, 1, FAST)
    await inbox.receive("syn_a", entry(1))
    await inbox.receive("syn_a", entry(2))
    try:
        workers.notify("syn_a")
        await until(lambda: inbox_empty(inbox))
    finally:
        await workers.close()
    assert turns.calls == [1, 1, 1, 2]


class HeadFailsOnce(Inbox):
    failed = False

    async def head(self, learner_key: str) -> InboxEntry | None:
        if not self.failed:
            self.failed = True
            raise aioredis.ConnectionError("injected")
        return await super().head(learner_key)


async def test_redis_error_in_head_does_not_end_the_worker(
    redis_client: aioredis.Redis,
) -> None:
    inbox = HeadFailsOnce(redis_client, REDIS_PREFIX, 10)
    turns = Turns(inbox, 0)
    workers = Workers(inbox, turns, 1, FAST, error_backoff=0.01)
    await inbox.receive("syn_a", entry(1))
    try:
        workers.notify("syn_a")
        await until(lambda: inbox_empty(inbox))
        await inbox.receive("syn_a", entry(2))
        workers.notify("syn_a")
        await until(lambda: inbox_empty(inbox))
    finally:
        await workers.close()
    assert turns.calls == [1, 2]


async def test_notify_restarts_a_dead_worker(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    turns = Turns(inbox, 0)
    workers = Workers(inbox, turns, 1, FAST)
    workers.notify("syn_a")
    dead = workers._tasks["syn_a"]
    dead.cancel()
    await asyncio.gather(dead, return_exceptions=True)
    await inbox.receive("syn_a", entry(1))
    try:
        workers.notify("syn_a")
        await until(lambda: inbox_empty(inbox))
    finally:
        await workers.close()
    assert turns.calls == [1]


@pytest.mark.parametrize(
    ("decision", "state", "pending"),
    [
        (Start(), None, True),
        (Start(), ThreadView(4, ()), True),
        (Resume(), ThreadView(5, ("teacher",)), True),
        (Resume(), ThreadView(5, ("send",)), True),
        (Resume(), ThreadView(5, ("commit",)), False),
        (Complete(), ThreadView(5, ()), False),
    ],
    ids=["start", "start-after-earlier", "resume-teacher", "resume-send", "resume-commit", "done"],
)
def test_reply_pending_table(
    decision: Start | Resume | Complete, state: ThreadView | None, pending: bool
) -> None:
    assert reply_pending(decision, state) is pending


@pytest.mark.parametrize(
    ("spec", "update_id", "attempt", "node", "raises"),
    [
        (None, 1, 1, "teacher", False),
        ("1:2", 1, 1, "teacher", True),
        ("1:2", 1, 2, "teacher", True),
        ("1:2", 1, 3, "teacher", False),
        ("1:2", 2, 1, "teacher", False),
        ("1:2", 1, 1, "sentinel", False),
        ("1:2:sentinel", 1, 1, "sentinel", True),
        ("1:2:sentinel", 1, 1, "teacher", False),
    ],
)
def test_turn_fault_hook(
    monkeypatch: pytest.MonkeyPatch,
    spec: str | None,
    update_id: int,
    attempt: int,
    node: str,
    raises: bool,
) -> None:
    if spec is None:
        monkeypatch.delenv(FAIL_TURN_ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(FAIL_TURN_ENV_VAR, spec)
    if raises:
        with pytest.raises(RuntimeError):
            turn_fault(update_id, attempt, node)
    else:
        turn_fault(update_id, attempt, node)


async def test_startup_recovery_types_before_an_unsent_reply_only(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key
    typed: list[str] = []

    async def typing(key: str) -> None:
        typed.append(key)

    runner = TurnRunner(harness.graph, inbox, harness.sessions, typing, 4)
    await inbox.receive(learner_key, entry(1))
    await runner.run(learner_key, entry(1), origin="worker")
    assert typed == []
    await inbox.receive(learner_key, entry(2))
    await runner.run(learner_key, entry(2), origin="startup")
    assert typed == [learner_key]
    await inbox.receive(learner_key, entry(3))
    await harness.run_turn(3, "three")
    await runner.run(learner_key, entry(3), origin="startup")
    assert typed == [learner_key]


async def test_persistent_fault_fails_at_the_same_node_on_every_attempt(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FAIL_TURN_ENV_VAR, "1:99")
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(learner_key, entry(1))
    config = {"configurable": {"thread_id": learner_key}}
    for attempt in range(1, 6):
        await inbox.begin_attempt(1)
        with pytest.raises(RuntimeError, match="injected turn fault"):
            await runner.run(learner_key, entry(1))
        snapshot = await harness.graph.aget_state(config)
        assert snapshot.next == ("teacher",), attempt
    assert harness.delivered == []


async def _no_typing(_: str) -> None:
    return None


async def _stop_before_commit(
    harness: Harness,  # noqa: F811
    learner_key: str,
    update_id: int,
    text: str = "hi",
) -> None:
    config = {"configurable": {"thread_id": learner_key}}
    state = {"learner_key": learner_key, "update_id": update_id, "text": text}
    async for _ in harness.graph.astream(
        state, config, stream_mode="updates", durability="sync", interrupt_after=["send"]
    ):
        pass
    assert (await harness.graph.aget_state(config)).next == ("commit",)


async def test_recover_all_abandons_an_exhausted_turn_without_running_it(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(learner_key, entry(1))
    for _ in range(4):
        await inbox.begin_attempt(1)
    await inbox.record_error(1, "RuntimeError")
    caplog.set_level(logging.INFO)
    for _ in range(3):
        await runner.recover_all()
    abandons = [r.getMessage() for r in caplog.records if "turn abandoned" in r.getMessage()]
    assert abandons == [
        f"turn abandoned learner={learner_key} update_id=1 attempts=4 error=RuntimeError"
    ]
    assert not any("node=" in r.getMessage() for r in caplog.records)
    assert harness.delivered == []
    assert await inbox.learners() == []


async def test_recover_all_counts_up_to_the_cap_then_abandons(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FAIL_TURN_ENV_VAR, "1:99")
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(learner_key, entry(1))
    for _ in range(6):
        await runner.recover_all()
    assert await inbox.learners() == []
    assert await inbox.attempts(1) == 0


async def test_recover_all_still_commits_a_delivered_reply_at_the_cap(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(learner_key, entry(1))
    await _stop_before_commit(harness, learner_key, 1)
    for _ in range(4):
        await inbox.begin_attempt(1)
    delivered = len(harness.delivered)
    await runner.recover_all()
    assert await inbox.learners() == []
    assert len(harness.delivered) == delivered == 1
    config = {"configurable": {"thread_id": learner_key}}
    assert (await harness.graph.aget_state(config)).next == ()


async def test_recover_all_only_acks_a_completed_turn_at_the_cap(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(learner_key, entry(1))
    await harness.run_turn(1, "hi")
    for _ in range(4):
        await inbox.begin_attempt(1)
    await inbox.record_error(1, "RuntimeError")
    caplog.set_level(logging.INFO)
    await runner.recover_all()
    assert not [r for r in caplog.records if "abandon" in r.getMessage()]
    assert await inbox.learners() == []
    assert await inbox.attempts(1) == 0
    assert len(harness.delivered) == 1


async def _turn_row_count(harness: Harness) -> int:  # noqa: F811
    async with harness.sessions() as session:
        return await session.scalar(select(func.count()).select_from(ConversationTurn)) or 0


@pytest.mark.parametrize(
    ("failures", "rows", "abandoned"),
    [(0, 2, False), (COMMIT_EXTRA_ATTEMPTS - 1, 2, False), (COMMIT_EXTRA_ATTEMPTS, 0, True)],
    ids=["clean", "clears-in-time", "never-clears"],
)
async def test_commit_at_the_cap_is_bounded_and_never_sends_a_second_reply(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    failures: int,
    rows: int,
    abandoned: bool,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    learner_key = harness.learner.learner_key
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(learner_key, entry(1))
    await _stop_before_commit(harness, learner_key, 1)
    for _ in range(4):
        await inbox.begin_attempt(1)
    real_run = TurnRunner.run
    runs: list[int] = []

    async def killed_in_commit(self: TurnRunner, *args: object, **kwargs: object) -> None:
        runs.append(1)
        if len(runs) <= failures:
            raise RuntimeError("process killed inside commit")
        await real_run(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(TurnRunner, "run", killed_in_commit)
    caplog.set_level(logging.INFO)
    for _ in range(COMMIT_EXTRA_ATTEMPTS + 3):
        await runner.recover_all()
    lines = [r.getMessage() for r in caplog.records if "commit abandoned" in r.getMessage()]
    assert lines == (
        [f"commit abandoned after reply sent learner={learner_key} update_id=1 attempts=7"]
        if abandoned
        else []
    )
    assert not [r for r in caplog.records if "turn abandoned" in r.getMessage()]
    assert len(runs) == min(failures + 1, COMMIT_EXTRA_ATTEMPTS)
    assert await inbox.learners() == []
    assert await _turn_row_count(harness) == rows
    assert len(harness.delivered) == 1


class Exited(Exception):
    pass


@pytest.mark.parametrize(
    ("text", "source"),
    [
        (f"{DISTRESS_MARKER} synthetic", EscalationSource.DISTRESS),
        (f"hello {verdicts_marker('ESCALATE')}", EscalationSource.SENTINEL_ESCALATE),
    ],
    ids=["distress", "sentinel"],
)
async def test_the_commit_bound_never_acks_a_turn_with_a_pending_escalation(
    harness: Harness,  # noqa: F811
    redis_client: aioredis.Redis,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    source: EscalationSource,
) -> None:
    def fake_exit(code: int) -> None:
        raise Exited

    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    a = harness.learner.learner_key
    b = (await enrol_synthetic(harness.sessions)).learner_key
    runner = TurnRunner(harness.graph, inbox, harness.sessions, _no_typing, 4)
    await inbox.receive(a, entry(1, text))
    await _stop_before_commit(harness, a, 1, text)
    for _ in range(4):
        await inbox.begin_attempt(1)
    await inbox.receive(b, entry(2))
    monkeypatch.setattr(crashpoints.os, "_exit", fake_exit)
    monkeypatch.setenv(CRASH_ENV_VAR, "after_send:1")
    caplog.set_level(logging.INFO)
    for _ in range(COMMIT_EXTRA_ATTEMPTS + 3):
        await runner.recover_all()
    pending = [
        r
        for r in caplog.records
        if r.getMessage()
        == f"escalation pending, commit left to the worker learner={a} update_id=1 attempts=7"
    ]
    assert len(pending) == 3
    assert all(r.levelno == logging.ERROR for r in pending)
    assert "commit abandoned" not in caplog.text
    assert await inbox.head(a) == entry(1, text)
    assert await inbox.head(b) is None
    assert [key for key, _ in harness.delivered] == [a, b]
    assert await escalations(harness.sessions) == []
    workers = Workers(inbox, runner.run, 1, FAST, error_backoff=0.01, abandon=runner.abandon)
    try:
        workers.notify(a)
        await until(lambda: _logged(caplog, "worker error learner=" + a, 2))
        assert await inbox.head(a) == entry(1, text)
        monkeypatch.delenv(CRASH_ENV_VAR)
        await until(lambda: inbox_empty(inbox))
    finally:
        await workers.close()
    assert [item.source for item in await escalations(harness.sessions)] == [source]
    assert [key for key, _ in harness.delivered] == [a, b]


async def _logged(caplog: pytest.LogCaptureFixture, needle: str, count: int) -> bool:
    return caplog.text.count(needle) >= count


async def test_waiting_for_a_slot_does_not_use_an_attempt(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    release = asyncio.Event()
    started = asyncio.Event()

    async def holder(learner_key: str, item: InboxEntry) -> None:
        started.set()
        await release.wait()
        await inbox.ack(learner_key, item.update_id)

    async def quick(learner_key: str, item: InboxEntry) -> None:
        await inbox.ack(learner_key, item.update_id)

    slow = Workers(inbox, holder, 1, FAST)
    await inbox.receive("syn_a", entry(1))
    await inbox.receive("syn_b", entry(2))
    try:
        slow.notify("syn_a")
        await started.wait()
        slow._run_turn = quick
        slow.notify("syn_b")
        await REAL_SLEEP(0.1)
        assert await inbox.attempts(2) == 0
        release.set()
        await until(lambda: inbox_empty(inbox))
    finally:
        await slow.close()
