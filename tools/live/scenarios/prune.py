import asyncio

from tools.live.checks import row_count
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario

CRASH_EXIT = 137
TURNS = 20
CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
LEARNER_SCHEMAS = "('public', 'identity', 'raw')"


def checkpoint_threads(env: LiveEnv) -> set[str]:
    threads: set[str] = set()
    for table in CHECKPOINT_TABLES:
        threads |= {r[0] for r in env.query(f"SELECT DISTINCT thread_id FROM langgraph.{table}")}
    return threads


def learner_table_counts(env: LiveEnv) -> dict[str, int]:
    names = env.query(
        "SELECT schemaname || '.' || tablename FROM pg_tables "
        f"WHERE schemaname IN {LEARNER_SCHEMAS} AND tablename <> 'alembic_version'"
    )
    return {name: env.query(f"SELECT count(*) FROM {name}")[0][0] for (name,) in names}


async def wait_for(predicate, within: float) -> bool:
    deadline = asyncio.get_running_loop().time() + within
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.2)
    return predicate()


async def held_turn_run() -> list[Check]:
    async with live_env("prune_held") as env:
        learners = [await env.enrol(f"L{i}") for i in range(TURNS)]
        held = learners[0]
        env.start_bot(
            extra_env={
                "CHECKPOINT_PRUNE_INTERVAL_SECONDS": "5",
                "CHECKPOINT_PRUNE_MIN_AGE_SECONDS": "0",
                "TEST_HOLD_DELIVERY_FOR": held.learner_key,
            }
        )
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        for learner in learners:
            env.fake.inject(learner.telegram_user_id, "hello")
        others = [learner.telegram_user_id for learner in learners[1:]]
        await env.fake.wait_until(lambda: all(env.fake.sent_to(chat_id) for chat_id in others), 20)
        await asyncio.sleep(1.0)
        before = learner_table_counts(env)
        only_held = await wait_for(lambda: checkpoint_threads(env) == {held.learner_key}, 20)
        await asyncio.sleep(6)
        after = learner_table_counts(env)
        log = env.log_text()
        held_inbox = await env.redis.llen(f"{env.redis_prefix}inbox:{held.learner_key}")
        return [
            Check(
                "19 finished threads pruned and only the held thread has checkpoint rows",
                only_held,
                str(sorted(checkpoint_threads(env))),
            ),
            Check("the held learner got no reply", not env.fake.sent_to(held.telegram_user_id)),
            Check("the held learner's inbox entry is still present", held_inbox == 1),
            Check("learner table row counts match before and after the prune", before == after),
            Check(
                "the log never reports pruning the held learner",
                f"pruned checkpoints learner={held.learner_key}" not in log,
            ),
            Check(
                "the log reports 19 pruned threads",
                log.count("pruned checkpoints learner=") == TURNS - 1,
                str(log.count("pruned checkpoints learner=")),
            ),
            *env.unexpected_crashes(),
        ]


async def crash_run() -> list[Check]:
    async with live_env("prune_crash") as env:
        a = await env.enrol("A")
        env.fake.inject(a.telegram_user_id, "hello", 1)
        first = env.start_bot(crash_at="after_send:1")
        code = await first.wait_exit(20)
        crashed_with_state = checkpoint_threads(env) == {a.learner_key}
        second = env.start_bot(
            extra_env={
                "CHECKPOINT_PRUNE_INTERVAL_SECONDS": "1",
                "CHECKPOINT_PRUNE_MIN_AGE_SECONDS": "0",
            }
        )
        await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 15)
        pruned = await wait_for(lambda: checkpoint_threads(env) == set(), 15)
        await asyncio.sleep(1.5)
        log = second.log_path.read_text()
        skipped_at = log.find("kept_inbox=1")
        resumed_at = log.find(f"decision=Resume learner={a.learner_key}")
        pruned_at = log.find(f"pruned checkpoints learner={a.learner_key}")
        return [
            Check("the bot crashed at after_send", code == CRASH_EXIT, str(code)),
            Check("the crashed turn left checkpoints behind", crashed_with_state),
            Check(
                "the pruner skipped the thread before recovery resumed it",
                0 <= skipped_at < resumed_at,
                f"{skipped_at} {resumed_at}",
            ),
            Check(
                "the pruner deleted the thread only after recovery finished it",
                pruned and resumed_at < pruned_at,
                f"{resumed_at} {pruned_at}",
            ),
            Check(
                "A received exactly one sendMessage",
                len(env.fake.sent_to(a.telegram_user_id)) == 1,
            ),
            Check(
                "the turn's rows exist exactly once",
                row_count(env, "learner_turns", a.learner_key) == 1
                and row_count(env, "teacher_turns", a.learner_key) == 1
                and row_count(env, "reviews", a.learner_key) == 1,
            ),
            *env.unexpected_crashes(),
        ]


async def abandoned_run() -> list[Check]:
    """A turn left mid-graph whose inbox entry is gone, as PR 24 leaves an abandoned turn."""
    async with live_env("prune_abandoned") as env:
        a = await env.enrol("A")
        env.fake.inject(a.telegram_user_id, "hello", 1)
        first = env.start_bot(crash_at="mid_graph:1")
        code = await first.wait_exit(20)
        crashed_with_state = checkpoint_threads(env) == {a.learner_key}
        prefix = env.redis_prefix
        await env.redis.delete(f"{prefix}inbox:{a.learner_key}", f"{prefix}seen:1")
        await env.redis.srem(f"{prefix}inbox:learners", a.learner_key)
        env.start_bot(
            extra_env={
                "CHECKPOINT_PRUNE_INTERVAL_SECONDS": "1",
                "CHECKPOINT_PRUNE_MIN_AGE_SECONDS": "0",
            }
        )
        pruned = await wait_for(lambda: checkpoint_threads(env) == set(), 15)
        log = env.log_text()
        return [
            Check("the bot crashed at mid_graph", code == CRASH_EXIT, str(code)),
            Check("the crashed turn left checkpoints behind", crashed_with_state),
            Check("the pruner removed the abandoned thread", pruned),
            Check(
                "the log reports the prune",
                f"pruned checkpoints learner={a.learner_key}" in log,
            ),
            Check("A never received a reply", not env.fake.sent_to(a.telegram_user_id)),
            *env.unexpected_crashes(),
        ]


@scenario
async def prune() -> list[Check]:
    return [*await held_turn_run(), *await crash_run(), *await abandoned_run()]
