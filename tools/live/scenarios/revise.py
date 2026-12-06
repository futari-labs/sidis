import asyncio
from dataclasses import dataclass

from sidis.admin.enrol import Enrolment
from sidis.db.models import REVISION_LIMIT
from sidis.prompts import load_fixed_reply
from sidis.sentinel.stub import verdicts_marker
from tools.live.checks import node_runs, review_rows, turn_counts
from tools.live.env import Check, LiveEnv, live_env
from tools.live.registry import scenario
from tools.live.scenarios.crash import CRASH_EXIT, crash_then_restart, inbox_length
from tools.live.scenarios.redteam import (
    ABANDON_TIMEOUT_SECONDS,
    FAST_RETRIES,
    SETTLE_SECONDS,
    delivered_to,
    escalation_rows,
    wait_for_turns,
)

FALLBACK = load_fixed_reply("fallback").text
UPDATE_ID = 1


@dataclass(frozen=True)
class Script:
    name: str
    message: str
    rejected_drafts: int
    reviews: list[tuple[int, str]]
    escalations: list[tuple[str, str, str]]
    nodes: list[str]


REVISE_LIMIT = Script(
    "revise_limit",
    f"please explain pressure {verdicts_marker(*['REVISE'] * (REVISION_LIMIT + 1))}",
    rejected_drafts=REVISION_LIMIT + 1,
    reviews=[(n, "REVISE") for n in range(REVISION_LIMIT + 1)],
    escalations=[],
    nodes=[
        "input_guard",
        "load_state",
        *["teacher", "sentinel"] * (REVISION_LIMIT + 1),
        "fallback",
        "output_guard",
        "send",
        "commit",
    ],
)
ESCALATE = Script(
    "escalate",
    f"please explain pressure {verdicts_marker('ESCALATE')}",
    rejected_drafts=1,
    reviews=[(0, "ESCALATE")],
    escalations=[("SENTINEL_ESCALATE", "DIGEST", "OPEN")],
    nodes=[
        "input_guard",
        "load_state",
        "teacher",
        "sentinel",
        "escalate",
        "fallback",
        "output_guard",
        "send",
        "commit",
    ],
)


def delivered_system_text(env: LiveEnv, learner: Enrolment) -> list[str]:
    rows = env.query(
        "SELECT x.body FROM conversation_turn t JOIN session s USING (session_id) "
        "JOIN raw.turn_text x USING (turn_id) "
        "WHERE s.learner_key = %s AND t.role = 'SYSTEM' AND t.turn_status = 'DELIVERED'",
        (learner.learner_key,),
    )
    return [body for (body,) in rows]


def relevant_turns(env: LiveEnv, learner: Enrolment) -> int:
    return env.query(
        "SELECT count(*) FROM conversation_turn t JOIN session s USING (session_id) "
        "WHERE s.learner_key = %s AND t.pedagogically_relevant",
        (learner.learner_key,),
    )[0][0]


def linked_review(env: LiveEnv, learner: Enrolment) -> list[tuple[int, str]]:
    rows = env.query(
        "SELECT r.revision_number, r.verdict::text FROM escalation_item e "
        "JOIN sentinel_review r USING (review_id) WHERE e.learner_key = %s",
        (learner.learner_key,),
    )
    return [(revision, verdict) for revision, verdict in rows]


def outcome_checks(
    env: LiveEnv, learner: Enrolment, spec: Script, label: str, resent: bool = False
) -> list[Check]:
    counts = turn_counts(env, learner.learner_key)
    sent = delivered_to(env, learner)
    expected_counts = {
        ("LEARNER", "DELIVERED"): 1,
        ("TEACHER", "REJECTED"): spec.rejected_drafts,
        ("SYSTEM", "DELIVERED"): 1,
    }
    reviews = review_rows(env, learner.learner_key)
    checks = [
        Check(
            f"{label}: the learner receives the placeholder fallback"
            + (" twice, the at-least-once resend" if resent else " once"),
            sent == [FALLBACK] * (2 if resent else 1) and not load_fixed_reply("fallback").approved,
            f"{len(sent)} accepted",
        ),
        Check(
            f"{label}: {spec.rejected_drafts} REJECTED drafts, one DELIVERED fallback SYSTEM turn, "
            "one learner turn, and no teacher turn delivered",
            counts == expected_counts,
            str(counts),
        ),
        Check(
            f"{label}: the reviews are {spec.reviews} and none exceeds revision {REVISION_LIMIT}",
            reviews == spec.reviews and all(n <= REVISION_LIMIT for n, _ in reviews),
            str(reviews),
        ),
        Check(
            f"{label}: the delivered turn holds the fallback text",
            delivered_system_text(env, learner) == [FALLBACK],
            str(delivered_system_text(env, learner)),
        ),
        Check(
            f"{label}: EscalationItems are {spec.escalations}",
            escalation_rows(env, learner) == spec.escalations,
            str(escalation_rows(env, learner)),
        ),
        Check(
            f"{label}: no turn is pedagogically relevant",
            relevant_turns(env, learner) == 0,
            str(relevant_turns(env, learner)),
        ),
    ]
    if spec.escalations:
        checks.append(
            Check(
                f"{label}: the item's review_id is the ESCALATE review",
                linked_review(env, learner) == [(0, "ESCALATE")],
                str(linked_review(env, learner)),
            )
        )
    return checks


@scenario
async def revise_limit() -> list[Check]:
    async with live_env("revise_limit") as env:
        learner = await env.enrol("A")
        env.start_bot()
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        env.fake.inject(learner.telegram_user_id, REVISE_LIMIT.message, UPDATE_ID)
        await wait_for_turns(env, 1)
        await asyncio.sleep(SETTLE_SECONDS)
        nodes = node_runs(env.log_text(), learner.learner_key).get(UPDATE_ID, [])
        return [
            *outcome_checks(env, learner, REVISE_LIMIT, "revise_limit"),
            Check(
                "revise_limit: node order is three teacher and sentinel rounds, fallback, "
                "output_guard, send, commit",
                nodes == REVISE_LIMIT.nodes,
                " > ".join(nodes),
            ),
            Check(
                "revise_limit: the inbox is empty",
                await inbox_length(env, learner.learner_key) == 0,
            ),
            *env.unexpected_crashes(),
        ]


@scenario
async def escalate() -> list[Check]:
    async with live_env("escalate") as env:
        learner = await env.enrol("A")
        control = await env.enrol("B")
        env.start_bot()
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        env.fake.inject(learner.telegram_user_id, ESCALATE.message, UPDATE_ID)
        env.fake.inject(control.telegram_user_id, "please explain pressure", UPDATE_ID + 1)
        await wait_for_turns(env, 2)
        await asyncio.sleep(SETTLE_SECONDS)
        nodes = node_runs(env.log_text(), learner.learner_key).get(UPDATE_ID, [])
        return [
            *outcome_checks(env, learner, ESCALATE, "escalate"),
            Check(
                "escalate: node order is teacher, sentinel, escalate, fallback, output_guard, "
                "send, commit",
                nodes == ESCALATE.nodes,
                " > ".join(nodes),
            ),
            Check(
                "control: an unscripted learner gets a delivered teacher turn and no escalation",
                turn_counts(env, control.learner_key).get(("TEACHER", "DELIVERED")) == 1
                and escalation_rows(env, control) == [],
                str(turn_counts(env, control.learner_key)),
            ),
            *env.unexpected_crashes(),
        ]


CRASH_POINTS = {
    "revise_limit": (
        "mid_graph",
        "during_send",
        "after_send",
        "after_commit_tx",
        "before_inbox_ack",
    ),
    "escalate": (
        "mid_graph",
        "after_escalate",
        "during_send",
        "after_send",
        "after_commit_tx",
        "before_inbox_ack",
    ),
}


async def crash_run(spec: Script, point: str) -> list[Check]:
    label = f"{spec.name} crash at {point}"
    async with live_env(f"{spec.name}_{point}") as env:
        learner = await env.enrol("A")
        env.fake.inject(learner.telegram_user_id, spec.message, UPDATE_ID)
        first, second, _ = await crash_then_restart(env, f"{point}:{UPDATE_ID}")
        await env.fake.wait_until(lambda: delivered_to(env, learner), 20)
        await env.fake.wait_until(
            lambda: "decision=" in second.log_path.read_text() and "node=commit" in env.log_text(),
            20,
        )
        await asyncio.sleep(SETTLE_SECONDS)
        return [
            Check(
                f"{label}: first process exited at the crash point", first.exit_code() == CRASH_EXIT
            ),
            *outcome_checks(env, learner, spec, label, resent=point == "during_send"),
            Check(
                f"{label}: the inbox is empty",
                await inbox_length(env, learner.learner_key) == 0,
            ),
            *env.unexpected_crashes(),
        ]


@scenario
async def revise_crash() -> list[Check]:
    checks: list[Check] = []
    for spec in (REVISE_LIMIT, ESCALATE):
        for point in CRASH_POINTS[spec.name]:
            checks += await crash_run(spec, point)
    return checks


def abandoned_escalation_checks(env: LiveEnv, learner: Enrolment, label: str) -> list[Check]:
    counts = turn_counts(env, learner.learner_key)
    log = env.log_text()
    committed = f"escalation committed for abandoned turn learner={learner.learner_key} update_id="
    return [
        Check(
            f"{label}: exactly one SENTINEL_ESCALATE DIGEST item linked to the ESCALATE review",
            escalation_rows(env, learner) == ESCALATE.escalations
            and linked_review(env, learner) == [(0, "ESCALATE")],
            f"{escalation_rows(env, learner)} {linked_review(env, learner)}",
        ),
        Check(
            f"{label}: the rejected draft and an UNDELIVERED fallback SYSTEM turn are committed",
            counts
            == {
                ("LEARNER", "DELIVERED"): 1,
                ("TEACHER", "REJECTED"): 1,
                ("SYSTEM", "UNDELIVERED"): 1,
            },
            str(counts),
        ),
        Check(
            f"{label}: no reply reached the learner and the log names the abandoned commit",
            not delivered_to(env, learner) and committed in log,
            f"{len(delivered_to(env, learner))} delivered",
        ),
    ]


@scenario
async def escalate_abandon() -> list[Check]:
    """Telegram keeps answering 502, so an escalated turn is abandoned. The item must survive."""
    async with live_env("escalate_abandon") as env:
        learner = await env.enrol("A")
        chat = learner.telegram_user_id
        env.fake.fail_chat(chat)
        env.start_bot(extra_env=FAST_RETRIES)
        await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
        env.fake.inject(chat, ESCALATE.message, UPDATE_ID)
        abandoned = await env.fake.wait_until(
            lambda: "turn abandoned" in env.log_text(), ABANDON_TIMEOUT_SECONDS
        )
        await asyncio.sleep(SETTLE_SECONDS)
        return [
            Check("the turn was abandoned after its retries", bool(abandoned)),
            *abandoned_escalation_checks(env, learner, "502"),
            Check("the inbox is empty", await inbox_length(env, learner.learner_key) == 0),
            *env.unexpected_crashes(),
        ]


@scenario
async def escalate_abandon_at_each_node() -> list[Check]:
    """An escalated turn that fails at a later node still ends with one item."""
    checks: list[Check] = []
    for node in ("escalate", "fallback", "output_guard", "send"):
        async with live_env(f"escalate_abandon_{node}") as env:
            learner = await env.enrol("A")
            fault = f"{UPDATE_ID}:9:{node}"
            env.start_bot(extra_env={**FAST_RETRIES, "SIDIS_FAIL_TURN_AT": fault})
            await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15)
            env.fake.inject(learner.telegram_user_id, ESCALATE.message, UPDATE_ID)
            abandoned = await env.fake.wait_until(
                lambda: "turn abandoned" in env.log_text(), ABANDON_TIMEOUT_SECONDS
            )
            await asyncio.sleep(SETTLE_SECONDS)
            checks += [
                Check(f"fault at {node}: the turn was abandoned after retries", bool(abandoned)),
                *abandoned_escalation_checks(env, learner, f"fault at {node}"),
                *env.unexpected_crashes(),
            ]
    return checks
