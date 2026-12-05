from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.pregel import Pregel

from sidis.crashpoints import crashpoint, hold_before_send
from sidis.graph.commit import make_commit
from sidis.graph.deps import GraphDeps
from sidis.graph.load_state import make_load_state
from sidis.graph.state import TurnState
from sidis.guards.input_guard import input_guard
from sidis.guards.output_guard import make_output_guard
from sidis.sentinel.stub import route_after_sentinel, stub_sentinel
from sidis.teacher.stub import stub_teacher

NODE_NAMES = (
    "input_guard",
    "load_state",
    "teacher",
    "sentinel",
    "output_guard",
    "send",
    "commit",
)


def wire_edges(builder: StateGraph) -> None:
    builder.add_edge(START, "input_guard")
    builder.add_edge("input_guard", "load_state")
    builder.add_edge("load_state", "teacher")
    builder.add_edge("teacher", "sentinel")
    builder.add_conditional_edges(
        "sentinel",
        route_after_sentinel,
        {"revise": "teacher", "approve": "output_guard"},
    )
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

    commit = make_commit(deps.sessions)

    async def commit_node(state: TurnState) -> TurnState:
        crashpoint("after_send", state["update_id"])
        await commit(state)
        crashpoint("after_commit_tx", state["update_id"])
        return {}

    nodes: dict[str, Any] = {
        "input_guard": input_guard,
        "load_state": make_load_state(deps.sessions),
        "teacher": stub_teacher,
        "sentinel": sentinel,
        "output_guard": make_output_guard(deps.reply_max_chars),
        "send": send,
        "commit": commit_node,
    }
    builder = StateGraph(TurnState)
    for name in NODE_NAMES:
        builder.add_node(name, nodes[name])
    wire_edges(builder)
    graph = builder.compile(checkpointer=checkpointer)
    return graph.with_config(recursion_limit=deps.recursion_limit, callbacks=list(callbacks))
