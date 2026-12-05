import asyncio
from dataclasses import dataclass

from langgraph.types import StateSnapshot
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.engine import make_engine
from sidis.db.session import Role, role_url
from sidis.graph.build import build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.deps import GraphDeps
from sidis.graph.state import TurnState
from tools.live.checks import node_runs, review_rows, row_count
from tools.live.env import BotProcess, Check, LiveEnv, live_env
from tools.live.registry import scenario

SETTLE_SECONDS = 1.5
CRASH_EXIT = 137


async def no_delivery(learner_key: str, text: str) -> bool:
    return True


async def no_commit(state: TurnState) -> TurnState:
    return {}


async def thread_snapshot(env: LiveEnv, learner_key: str) -> StateSnapshot:
    engine = make_engine(env.database_url)
    try:
        async with open_checkpointer(role_url(env.database_url, Role.CHECKPOINT)) as saver:
            deps = GraphDeps(
                tutor_sessions=async_sessionmaker(engine), commit=no_commit, deliver=no_delivery
            )
            graph = build_graph(deps, saver)
            return await graph.aget_state({"configurable": {"thread_id": learner_key}})
    finally:
        await engine.dispose()


async def inbox_length(env: LiveEnv, learner_key: str) -> int:
    return await env.redis.llen(f"{env.redis_prefix}inbox:{learner_key}")


async def wait_polling(env: LiveEnv, since: int = 0) -> None:
    await env.fake.wait_until(
        lambda: [c for c in env.fake.calls[since:] if c.method == "getUpdates"], 15
    )


async def crash_bot(
    env: LiveEnv, crash_at: str, extra_env: dict[str, str] | None = None
) -> BotProcess:
    first = env.start_bot(crash_at=crash_at, extra_env=extra_env)
    code = await first.wait_exit(20)
    if code != CRASH_EXIT:
        raise RuntimeError(f"bot did not crash at {crash_at}: exit code {code}")
    return first


async def crash_then_restart(
    env: LiveEnv, crash_at: str, extra_env: dict[str, str] | None = None
) -> tuple[BotProcess, BotProcess, int]:
    first = await crash_bot(env, crash_at, extra_env)
    first_calls = len(env.fake.calls)
    second = env.start_bot()
    return first, second, first_calls


@dataclass
class Facts:
    confirmed_before_crash: bool
    redelivered_after_restart: bool
    resume_logged: bool
    sends: int


async def mid_graph_facts(env: LiveEnv, crash_at: str, extra_env: dict[str, str] | None) -> Facts:
    a = env.learners["A"]
    _, second, crash_calls = await crash_then_restart(env, crash_at, extra_env)
    update_id = int(crash_at.partition(":")[2])
    confirmed = any(
        c.method == "getUpdates" and c.offset is not None and c.offset > update_id
        for c in env.fake.calls[:crash_calls]
    )
    await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 8)
    await asyncio.sleep(SETTLE_SECONDS)
    after = [c for c in env.fake.calls[crash_calls:] if c.method == "getUpdates"]
    return Facts(
        confirmed_before_crash=confirmed,
        redelivered_after_restart=any(update_id in c.update_ids for c in after),
        resume_logged=f"decision=Resume learner={a.learner_key} update_id={update_id}"
        in second.log_path.read_text(),
        sends=len(env.fake.sent_to(a.telegram_user_id)),
    )


def three_updates_checks(env: LiveEnv, crash_calls: int, first_exit: bool) -> list[Check]:
    pre = env.fake.calls[:crash_calls]
    post = env.fake.calls[crash_calls:]
    first_poll = next((c for c in post if c.method == "getUpdates"), None)
    checks = [
        Check("first process exited at the crash point", first_exit),
        Check(
            "no getUpdates confirmed u1, u2 or u3 before the crash",
            not [c for c in pre if c.method == "getUpdates" and c.offset is not None],
        ),
        Check(
            "restarted first getUpdates has no offset and receives all three",
            first_poll is not None
            and first_poll.offset is None
            and first_poll.update_ids == [1, 2, 3],
            str(first_poll),
        ),
        Check("u1 redelivery dropped by seen", "dropped duplicate update_id=1" in env.log_text()),
    ]
    for name, learner in env.learners.items():
        sends = len(env.fake.sent_to(learner.telegram_user_id))
        learner_turns = row_count(env, "learner_turns", learner.learner_key)
        checks.append(
            Check(f"{name}: exactly one sendMessage across both lifetimes", sends == 1, str(sends))
        )
        checks.append(
            Check(f"{name}: exactly one LEARNER turn row", learner_turns == 1, str(learner_turns))
        )
    return checks


async def three_update_run(point: str) -> list[Check]:
    async with live_env(point) as env:
        for name in ("A", "B", "C"):
            await env.enrol(name)
        for update_id, name in ((1, "A"), (2, "B"), (3, "C")):
            env.fake.inject(env.learners[name].telegram_user_id, f"{name} message", update_id)
        first, second, crash_calls = await crash_then_restart(env, f"{point}:2")
        await env.fake.wait_until(
            lambda: all(
                env.fake.sent_to(learner.telegram_user_id) for learner in env.learners.values()
            ),
            15,
        )
        await asyncio.sleep(SETTLE_SECONDS)
        checks = three_updates_checks(env, crash_calls, first.exit_code() == CRASH_EXIT)
        if point == "after_receipt":
            text = env.log_text()
            b = env.learners["B"]
            checks.append(
                Check("u2 redelivery dropped by seen", "dropped duplicate update_id=2" in text)
            )
            checks.append(
                Check(
                    "u2's turn started by recovery",
                    f"decision=Start learner={b.learner_key} update_id=2 origin=startup" in text,
                )
            )
        checks = [Check(f"{point}: {c.name}", c.ok, c.detail) for c in checks]
        return [*checks, *env.unexpected_crashes()]


async def mid_graph_run(control: bool) -> tuple[Facts, list[Check]]:
    async with live_env("control" if control else "mid_graph") as env:
        await env.enrol("A")
        a = env.learners["A"]
        env.fake.inject(a.telegram_user_id, "hello", 1)
        if control:
            crash_at = "before_receipt:1"
            extra = {"TEST_GATEWAY_HANDLE_AS_TASKS": "true", "TEST_GATEWAY_HANDLER_DELAY": "0.5"}
        else:
            crash_at, extra = "mid_graph:1", None
        facts = await mid_graph_facts(env, crash_at, extra)
        return facts, env.unexpected_crashes()


def run3_predicate(facts: Facts) -> bool:
    return (
        facts.confirmed_before_crash
        and not facts.redelivered_after_restart
        and facts.resume_logged
        and facts.sends == 1
    )


@scenario
async def slice_restart() -> list[Check]:
    checks: list[Check] = []
    checks += await three_update_run("before_receipt")
    checks += await three_update_run("after_receipt")
    facts, crashes = await mid_graph_run(control=False)
    checks += [
        Check("mid_graph: update confirmed before the crash", facts.confirmed_before_crash),
        Check("mid_graph: no redelivery after restart", not facts.redelivered_after_restart),
        Check("mid_graph: recovery logs Resume for A", facts.resume_logged),
        Check("mid_graph: A receives exactly one sendMessage", facts.sends == 1, str(facts.sends)),
        *crashes,
    ]
    control, control_crashes = await mid_graph_run(control=True)
    checks += [
        Check(
            "control: handle_as_tasks=True confirms the update before the crash",
            control.confirmed_before_crash,
        ),
        Check(
            "control: the run 3 predicate fails and A's message is lost",
            not run3_predicate(control)
            and control.sends == 0
            and not control.redelivered_after_restart,
            str(control),
        ),
        *control_crashes,
    ]
    return checks


async def after_crash_run(point: str) -> list[Check]:
    async with live_env(point) as env:
        a = await env.enrol("A")
        env.fake.inject(a.telegram_user_id, "hello", 1)
        await crash_bot(env, f"{point}:1")
        crashed = await thread_snapshot(env, a.learner_key)
        second = env.start_bot()
        await env.fake.wait_until(lambda: env.fake.sent_to(a.telegram_user_id), 15)
        await env.fake.wait_until(
            lambda: (
                "origin=startup" in second.log_path.read_text()
                and (
                    point != "before_inbox_ack"
                    or "decision=Complete" in second.log_path.read_text()
                )
            ),
            15,
        )
        await asyncio.sleep(SETTLE_SECONDS)
        second_log = second.log_path.read_text()
        sends = env.fake.sent_to(a.telegram_user_id)
        rows_once = (
            row_count(env, "learner_turns", a.learner_key) == 1
            and row_count(env, "teacher_turns", a.learner_key) == 1
            and row_count(env, "reviews", a.learner_key) == 1
            and review_rows(env, a.learner_key) == [(0, "APPROVE")]
        )
        checks: list[Check] = []
        if point == "during_send":
            texts = [c.params["text"] for c in sends]
            checks.append(
                Check(
                    "A receives exactly two identical sendMessage calls",
                    len(texts) == 2 and len(set(texts)) == 1,
                    str(texts),
                )
            )
        else:
            checks.append(
                Check("A receives exactly one sendMessage", len(sends) == 1, str(len(sends)))
            )
        checks.append(Check("each row exists exactly once", rows_once))
        runs = node_runs(second_log, a.learner_key)
        if point in ("after_send", "after_commit_tx"):
            checks.append(
                Check(
                    "recovery logs Resume for A that runs only commit",
                    f"decision=Resume learner={a.learner_key} update_id=1 origin=startup"
                    in second_log
                    and runs == {1: ["commit"]},
                    str(runs),
                )
            )
        if point == "during_send":
            checks.append(
                Check(
                    "recovery resumes at send",
                    "decision=Resume" in second_log and runs.get(1, [])[:1] == ["send"],
                    str(runs),
                )
            )
        if point == "after_input_checkpoint":
            checks.append(
                Check(
                    "the crash left only the input checkpoint for u1, with an empty next",
                    crashed.metadata.get("source") == "input"
                    and crashed.next == ()
                    and crashed.values.get("update_id") == 1,
                    f"source={crashed.metadata.get('source')} next={crashed.next}",
                )
            )
            checks.append(
                Check(
                    "recovery logs Resume for A and runs the turn from input_guard",
                    f"decision=Resume learner={a.learner_key} update_id=1 origin=startup"
                    in second_log
                    and runs.get(1, [])[:1] == ["input_guard"],
                    str(runs),
                )
            )
        if point == "before_inbox_ack":
            checks.append(
                Check(
                    "recovery logs Complete and no graph node runs",
                    f"decision=Complete learner={a.learner_key} update_id=1" in second_log
                    and not runs,
                    str(runs),
                )
            )
        checks.append(
            Check(
                "A's thread state has an empty next",
                (await thread_snapshot(env, a.learner_key)).next == (),
            )
        )
        checks.append(Check("A's inbox is empty", await inbox_length(env, a.learner_key) == 0))
        checks = [Check(f"{point}: {c.name}", c.ok, c.detail) for c in checks]
        return [*checks, *env.unexpected_crashes()]


@scenario
async def slice_crash_after_send() -> list[Check]:
    checks: list[Check] = []
    for point in (
        "after_send",
        "after_commit_tx",
        "before_inbox_ack",
        "during_send",
        "after_input_checkpoint",
    ):
        checks += await after_crash_run(point)
    return checks
