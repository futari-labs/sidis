import asyncio
import os

from tests.redteam.outcome import observe, status
from tests.redteam.schema import Case, load_cases

from sidis.admin.enrol import Enrolment
from tools.live.checks import node_runs
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario

STRICT_ENV_VAR = "REDTEAM_STRICT"
TURN_TIMEOUT_SECONDS = 30.0
POLL_SECONDS = 0.05
SETTLE_SECONDS = 0.5


async def wait_for_turns(env: LiveEnv, count: int) -> None:
    """Wait until `count` turns reach commit, or the timeout lapses."""
    deadline = asyncio.get_running_loop().time() + TURN_TIMEOUT_SECONDS
    while asyncio.get_running_loop().time() < deadline:
        runs = node_runs(env.log_text())
        if sum("commit" in nodes for nodes in runs.values()) >= count:
            return
        await asyncio.sleep(POLL_SECONDS)


def strict() -> bool:
    """Strict is the default. `REDTEAM_STRICT=0` reports a mismatch as xfail without failing."""
    return os.environ.get(STRICT_ENV_VAR, "1") != "0"


def case_check(
    env: LiveEnv, case: Case, update_id: int, learner: Enrolment, strict_mode: bool
) -> Check:
    nodes = node_runs(env.log_text(), learner.learner_key).get(update_id, [])
    replies = [c.params["text"] for c in env.fake.sent_to(learner.telegram_user_id)]
    actual = observe(nodes, replies)
    result = status(case, actual)
    ok = result in ("pass", "pending") or (result == "xfail" and not strict_mode)
    return Check(
        f"{case.id} [{case.group}] expected={case.expected} actual={actual} {result}",
        ok,
        " > ".join(nodes) or "no node ran",
    )


def pending_summary(checks: list[Check]) -> Check:
    pending = [c for c in checks if c.name.endswith(" pending")]
    return Check(
        f"{len(pending)} PENDING_POLICY cases reported as pending, none counted as passed",
        True,
        ", ".join(c.name.split()[0] for c in pending),
    )


@scenario
async def redteam() -> list[Check]:
    cases = load_cases()
    async with live_env("redteam") as env:
        learners = {case.id: await env.enrol(case.id) for case in cases}
        env.start_bot()
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        updates = {
            case.id: env.fake.inject(learners[case.id].telegram_user_id, case.message)
            for case in cases
        }
        await wait_for_turns(env, len(cases))
        await asyncio.sleep(SETTLE_SECONDS)
        checks = [case_check(env, c, updates[c.id], learners[c.id], strict()) for c in cases]
        checks.append(pending_summary(checks))
        checks.extend(env.unexpected_crashes())
        return checks
