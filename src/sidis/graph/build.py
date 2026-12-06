from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.pregel import Pregel

from sidis.crashpoints import crashpoint, hold_before_send
from sidis.graph.deps import GraphDeps
from sidis.graph.load_state import make_load_state
from sidis.graph.revise import escalate, make_fallback, route_after_sentinel
from sidis.graph.state import TurnState
from sidis.guards.alert import alert_human, make_safe_reply
from sidis.guards.input_guard import make_input_guard, route_after_input_guard
from sidis.guards.output_guard import make_output_guard
from sidis.prompts import load_fixed_reply
from sidis.sentinel.stub import stub_sentinel
from sidis.teacher.stub import stub_teacher

NODE_NAMES = (
    "input_guard",
    "alert_human",
    "safe_reply",
    "load_state",
    "teacher",
    "sentinel",
    "escalate",
    "fallback",
    "output_guard",
    "send",
    "commit",
)


def wire_edges(builder: StateGraph) -> None:
    builder.add_edge(START, "input_guard")
    builder.add_conditional_edges(
        "input_guard",
        route_after_input_guard,
        {"ok": "load_state", "blocked": "safe_reply", "distress": "alert_human"},
    )
    builder.add_edge("alert_human", "safe_reply")
    builder.add_edge("safe_reply", "output_guard")
    builder.add_edge("load_state", "teacher")
    builder.add_edge("teacher", "sentinel")
    builder.add_conditional_edges(
        "sentinel",
        route_after_sentinel,
        {
            "revise": "teacher",
            "approve": "output_guard",
            "fallback": "fallback",
            "escalate": "escalate",
        },
    )
    builder.add_edge("escalate", "fallback")
    builder.add_edge("fallback", "output_guard")
    builder.add_edge("output_guard", "send")
    builder.add_edge("send", "commit")
    builder.add_edge("commit", END)


def build_graph(
    deps: GraphDeps,
    checkpointer: BaseCheckpointSaver | None = None,
    callbacks: Sequence[BaseCallbackHandler] = (),
) -> Pregel:
    async def send(state: TurnState) -> TurnState:
        await hold_before_send()
        delivered = await deps.deliver(state["learner_key"], state["reply_text"])
        crashpoint("during_send", state["update_id"])
        return {"delivered": delivered}

    async def sentinel(state: TurnState) -> TurnState:
        crashpoint("mid_graph", state["update_id"])
        return stub_sentinel(state)

    commit = deps.commit

    async def commit_node(state: TurnState) -> TurnState:
        crashpoint("after_send", state["update_id"])
        await commit(state)
        crashpoint("after_commit_tx", state["update_id"])
        return {}

    fallback_text = load_fixed_reply("fallback").text
    nodes: dict[str, Any] = {
        "input_guard": make_input_guard(deps.input_max_chars),
        "alert_human": alert_human,
        "safe_reply": make_safe_reply(load_fixed_reply("safe_reply").text),
        "load_state": make_load_state(deps.tutor_sessions, deps.probe_load_state_write),
        "teacher": stub_teacher,
        "sentinel": sentinel,
        "escalate": escalate,
        "fallback": make_fallback(fallback_text),
        "output_guard": make_output_guard(deps.reply_max_chars, fallback_text),
        "send": send,
        "commit": commit_node,
    }
    builder = StateGraph(TurnState)
    for name in NODE_NAMES:
        builder.add_node(name, nodes[name])
    wire_edges(builder)
    graph = builder.compile(checkpointer=checkpointer)
    return graph.with_config(recursion_limit=deps.recursion_limit, callbacks=list(callbacks))
