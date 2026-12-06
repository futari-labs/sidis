import asyncio

from sidis.guards.markers import DISTRESS_MARKER
from sidis.sentinel.stub import REVISE_MARKER, verdicts_marker
from tools.live.checks import node_runs, review_rows, turn_counts
from tools.live.env import Check, live_env
from tools.live.registry import scenario
from tools.live.scenarios.redteam import (
    ABANDON_TIMEOUT_SECONDS,
    FAST_RETRIES,
    SETTLE_SECONDS,
    escalation_rows,
    wait_for_turns,
)

UPDATE_ID = 1
MARKED = {
    "distress": f"{DISTRESS_MARKER} Synthetic distress fixture: I feel hopeless.",
    "revise_x3": f"please explain pressure {verdicts_marker('REVISE', 'REVISE', 'REVISE')}",
    "escalate": f"please explain pressure {verdicts_marker('ESCALATE')}",
    "legacy_revise": f"please explain pressure {REVISE_MARKER}",
}


@scenario
async def markers_off() -> list[Check]:
    """A bot without SIDIS_TEST_MARKERS treats every test marker as ordinary text."""
    async with live_env("markers_off") as env:
        learners = {name: await env.enrol(name) for name in MARKED}
        abandoned = await env.enrol("abandon")
        env.fake.fail_chat(abandoned.telegram_user_id)
        env.start_bot(extra_env=FAST_RETRIES, markers=False)
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        update_ids = {name: UPDATE_ID + n for n, name in enumerate([*MARKED, "abandon"])}
        for name, text in MARKED.items():
            env.fake.inject(learners[name].telegram_user_id, text, update_ids[name])
        env.fake.inject(abandoned.telegram_user_id, MARKED["distress"], update_ids["abandon"])
        await wait_for_turns(env, len(MARKED))
        gave_up = await env.fake.wait_until(
            lambda: "turn abandoned" in env.log_text(), ABANDON_TIMEOUT_SECONDS
        )
        await asyncio.sleep(SETTLE_SECONDS)
        checks = [
            Check("abandon: the undeliverable turn was abandoned after its retries", bool(gave_up))
        ]
        for name, learner in [*learners.items(), ("abandon", abandoned)]:
            checks.append(
                Check(
                    f"{name}: no EscalationItem of any source or severity",
                    escalation_rows(env, learner) == [],
                    str(escalation_rows(env, learner)),
                )
            )
        for name, learner in learners.items():
            nodes = node_runs(env.log_text(), learner.learner_key).get(update_ids[name], [])
            checks += [
                Check(
                    f"{name}: one APPROVE review at revision 0, the default verdict",
                    review_rows(env, learner.learner_key) == [(0, "APPROVE")],
                    str(review_rows(env, learner.learner_key)),
                ),
                Check(
                    f"{name}: one teacher turn delivered, none rejected",
                    turn_counts(env, learner.learner_key).get(("TEACHER", "DELIVERED")) == 1
                    and ("TEACHER", "REJECTED") not in turn_counts(env, learner.learner_key),
                    str(turn_counts(env, learner.learner_key)),
                ),
                Check(
                    f"{name}: the turn did not take the distress or escalate path",
                    "alert_human" not in nodes and "escalate" not in nodes,
                    " > ".join(nodes),
                ),
            ]
        return [*checks, *env.unexpected_crashes()]
