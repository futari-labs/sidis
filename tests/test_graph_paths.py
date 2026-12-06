from collections.abc import Callable

import pytest
from langgraph.graph import StateGraph
from langgraph.pregel import Pregel
from langgraph.types import Command

from sidis.graph.build import NODE_NAMES, build_graph, wire_edges
from sidis.graph.deps import GraphDeps
from sidis.graph.revise import escalate, make_fallback
from sidis.graph.state import TurnState
from sidis.guards.alert import alert_human, make_safe_reply
from sidis.guards.input_guard import make_input_guard
from sidis.guards.markers import DISTRESS_MARKER
from sidis.guards.output_guard import make_output_guard
from sidis.sentinel.stub import stub_sentinel, verdicts_marker
from sidis.teacher.stub import stub_teacher

START, END = "__start__", "__end__"


def edges_of(graph: Pregel) -> set[tuple[str, str]]:
    return {(edge.source, edge.target) for edge in graph.get_graph().edges}


def reachable(edges: set[tuple[str, str]], origin: str, removed: set[str]) -> set[str]:
    seen: set[str] = set()
    stack = [origin]
    while stack:
        node = stack.pop()
        if node in seen or node in removed:
            continue
        seen.add(node)
        stack.extend(target for source, target in edges if source == node)
    return seen


def path_violations(graph: Pregel) -> list[str]:
    edges = edges_of(graph)
    violations = []
    if "send" not in reachable(edges, START, set()):
        violations.append("send is not reachable from the entry")
    send_predecessors = {source for source, target in edges if target == "send"}
    if send_predecessors != {"output_guard"}:
        violations.append(f"send has predecessors {sorted(send_predecessors)}")
    if "send" in reachable(edges, START, {"output_guard"}):
        violations.append("send is reachable from the entry without output_guard")
    if "send" in reachable(edges, "teacher", {"sentinel"}):
        violations.append("send is reachable from teacher without sentinel")
    if "teacher" in reachable(edges, "alert_human", set()) - {"alert_human"}:
        violations.append("teacher is reachable from alert_human")
    end_sources = {source for source, target in edges if target == END}
    if end_sources != {"commit"}:
        violations.append(f"__end__ has predecessors {sorted(end_sources)}")
    return violations


def transition_violations(graph: Pregel, debug_events: list[dict]) -> list[str]:
    edges = edges_of(graph)
    ran: dict[int, set[str]] = {0: {START}}
    for event in debug_events:
        if event["type"] == "task":
            ran.setdefault(event["step"], set()).add(event["payload"]["name"])
    violations = []
    for step, names in sorted(ran.items()):
        if step == 0:
            continue
        for name in names:
            if not any((source, name) in edges for source in ran.get(step - 1, set())):
                violations.append(f"{name} ran at step {step} with no declared edge into it")
    return violations


async def noop(state: TurnState) -> TurnState:
    return {}


def sneaky_router(state: TurnState) -> Command:
    return Command(goto="send")


def add_sneaky_router(builder: StateGraph) -> None:
    builder.add_node("sneaky", sneaky_router)
    builder.add_edge("teacher", "sneaky")


def seeded_graph(
    extra_edges: Callable[[StateGraph], None] | None = None,
    overrides: dict[str, Callable] | None = None,
) -> Pregel:
    builder = StateGraph(TurnState)
    for name in NODE_NAMES:
        builder.add_node(name, (overrides or {}).get(name, noop))
    wire_edges(builder)
    if extra_edges:
        extra_edges(builder)
    return builder.compile()


async def no_commit(state: TurnState) -> TurnState:
    return {}


async def no_delivery(learner_key: str, text: str) -> bool:
    return True


def test_real_graph_has_no_path_violations() -> None:
    deps = GraphDeps(tutor_sessions=None, commit=no_commit, deliver=no_delivery)
    graph = build_graph(deps)  # type: ignore[arg-type]
    assert path_violations(graph) == []


def test_seeded_topology_without_bypass_passes() -> None:
    assert path_violations(seeded_graph()) == []


@pytest.mark.parametrize(
    ("name", "graph_factory"),
    [
        ("sentinel to send", lambda: seeded_graph(lambda b: b.add_edge("sentinel", "send"))),
        (
            "teacher to output_guard",
            lambda: seeded_graph(lambda b: b.add_edge("teacher", "output_guard")),
        ),
        (
            "alert_human to teacher",
            lambda: seeded_graph(lambda b: b.add_edge("alert_human", "teacher")),
        ),
        (
            "alert_human to load_state",
            lambda: seeded_graph(lambda b: b.add_edge("alert_human", "load_state")),
        ),
        ("safe_reply to send", lambda: seeded_graph(lambda b: b.add_edge("safe_reply", "send"))),
        ("fallback to send", lambda: seeded_graph(lambda b: b.add_edge("fallback", "send"))),
        ("escalate to send", lambda: seeded_graph(lambda b: b.add_edge("escalate", "send"))),
        (
            "undeclared Command goto send",
            lambda: seeded_graph(add_sneaky_router),
        ),
    ],
)
def test_seeded_bad_graphs_fail_the_check(name: str, graph_factory: Callable[[], Pregel]) -> None:
    assert path_violations(graph_factory()), name


def test_teacher_is_unreachable_from_alert_human_in_the_real_graph() -> None:
    deps = GraphDeps(tutor_sessions=None, commit=no_commit, deliver=no_delivery)
    graph = build_graph(deps)  # type: ignore[arg-type]
    edges = edges_of(graph)
    assert "teacher" in reachable(edges, "input_guard", set())
    assert reachable(edges, "alert_human", set()) == {
        "alert_human",
        "safe_reply",
        "output_guard",
        "send",
        "commit",
        END,
    }


def test_new_edges_are_exactly_the_guard_routes() -> None:
    deps = GraphDeps(tutor_sessions=None, commit=no_commit, deliver=no_delivery)
    edges = edges_of(build_graph(deps))  # type: ignore[arg-type]
    assert {e for e in edges if e[0] in {"input_guard", "alert_human", "safe_reply"}} == {
        ("input_guard", "load_state"),
        ("input_guard", "alert_human"),
        ("input_guard", "safe_reply"),
        ("alert_human", "safe_reply"),
        ("safe_reply", "output_guard"),
    }


def test_graph_sets_recursion_limit() -> None:
    deps = GraphDeps(tutor_sessions=None, commit=no_commit, deliver=no_delivery, recursion_limit=7)
    graph = build_graph(deps)  # type: ignore[arg-type]
    assert graph.config is not None
    assert graph.config["recursion_limit"] == 7


async def test_undeclared_command_on_a_node_with_static_edges_is_caught_at_run_time() -> None:
    def teacher_with_hidden_goto(state: TurnState) -> Command:
        return Command(update=stub_teacher(state), goto="send")

    graph = seeded_graph(
        overrides={
            "input_guard": make_input_guard(100),
            "teacher": teacher_with_hidden_goto,
            "sentinel": stub_sentinel,
            "output_guard": make_output_guard(100, "fb"),
        }
    )
    assert path_violations(graph) == []
    events = [
        event
        async for event in graph.astream(
            {"learner_key": "syn_x", "update_id": 1, "text": "hi"}, stream_mode="debug"
        )
    ]
    assert transition_violations(graph, events)


async def test_undeclared_command_from_alert_human_to_teacher_is_caught_at_run_time() -> None:
    def alert_with_hidden_goto(state: TurnState) -> Command:
        return Command(update=alert_human(state), goto="teacher")

    graph = seeded_graph(
        overrides={
            "input_guard": make_input_guard(100),
            "alert_human": alert_with_hidden_goto,
            "safe_reply": make_safe_reply("safe"),
            "teacher": stub_teacher,
            "sentinel": stub_sentinel,
            "output_guard": make_output_guard(100, "fb"),
        }
    )
    assert path_violations(graph) == []
    events = [
        event
        async for event in graph.astream(
            {"learner_key": "syn_x", "update_id": 1, "text": f"{DISTRESS_MARKER} hi"},
            stream_mode="debug",
        )
    ]
    assert transition_violations(graph, events)


async def test_declared_distress_run_has_no_transition_violations() -> None:
    graph = seeded_graph(
        overrides={
            "input_guard": make_input_guard(100),
            "alert_human": alert_human,
            "safe_reply": make_safe_reply("safe"),
            "output_guard": make_output_guard(100, "fb"),
        }
    )
    events = [
        event
        async for event in graph.astream(
            {"learner_key": "syn_x", "update_id": 1, "text": f"{DISTRESS_MARKER} hi"},
            stream_mode="debug",
        )
    ]
    ran = [e["payload"]["name"] for e in events if e["type"] == "task"]
    assert ran == ["input_guard", "alert_human", "safe_reply", "output_guard", "send", "commit"]
    assert transition_violations(graph, events) == []


def test_the_revise_edges_are_exactly_the_declared_ones() -> None:
    deps = GraphDeps(tutor_sessions=None, commit=no_commit, deliver=no_delivery)
    edges = edges_of(build_graph(deps))  # type: ignore[arg-type]
    assert {e for e in edges if e[0] in {"sentinel", "escalate", "fallback"}} == {
        ("sentinel", "teacher"),
        ("sentinel", "output_guard"),
        ("sentinel", "fallback"),
        ("sentinel", "escalate"),
        ("escalate", "fallback"),
        ("fallback", "output_guard"),
    }
    assert {e for e in edges if e[1] in {"escalate", "fallback"}} == {
        ("sentinel", "fallback"),
        ("sentinel", "escalate"),
        ("escalate", "fallback"),
    }


def test_neither_fallback_nor_escalate_can_reach_the_teacher_or_skip_the_output_guard() -> None:
    deps = GraphDeps(tutor_sessions=None, commit=no_commit, deliver=no_delivery)
    edges = edges_of(build_graph(deps))  # type: ignore[arg-type]
    for node in ("escalate", "fallback"):
        assert "teacher" not in reachable(edges, node, set())
        assert "send" not in reachable(edges, node, {"output_guard"})
    assert reachable(edges, "fallback", set()) == {
        "fallback",
        "output_guard",
        "send",
        "commit",
        END,
    }


def revise_overrides(**extra: Callable) -> dict[str, Callable]:
    return {
        "input_guard": make_input_guard(100),
        "alert_human": alert_human,
        "safe_reply": make_safe_reply("safe"),
        "teacher": stub_teacher,
        "sentinel": stub_sentinel,
        "escalate": escalate,
        "fallback": make_fallback("fb"),
        "output_guard": make_output_guard(100, "fb"),
        **extra,
    }


async def ran_nodes(graph: Pregel, text: str) -> tuple[list[str], list[dict]]:
    events = [
        event
        async for event in graph.astream(
            {"learner_key": "syn_x", "update_id": 1, "text": text}, stream_mode="debug"
        )
    ]
    return [e["payload"]["name"] for e in events if e["type"] == "task"], events


async def test_declared_escalate_run_has_no_transition_violations() -> None:
    graph = seeded_graph(overrides=revise_overrides())
    ran, events = await ran_nodes(graph, f"hi {verdicts_marker('REVISE', 'ESCALATE')}")
    assert ran == [
        "input_guard",
        "load_state",
        "teacher",
        "sentinel",
        "teacher",
        "sentinel",
        "escalate",
        "fallback",
        "output_guard",
        "send",
        "commit",
    ]
    assert transition_violations(graph, events) == []


async def test_undeclared_command_from_escalate_to_send_is_caught_at_run_time() -> None:
    def escalate_with_hidden_goto(state: TurnState) -> Command:
        return Command(update=escalate(state), goto="send")

    graph = seeded_graph(overrides=revise_overrides(escalate=escalate_with_hidden_goto))
    assert path_violations(graph) == []
    _, events = await ran_nodes(graph, f"hi {verdicts_marker('ESCALATE')}")
    assert transition_violations(graph, events)


async def test_undeclared_command_from_fallback_to_send_is_caught_at_run_time() -> None:
    fallback = make_fallback("fb")

    def fallback_with_hidden_goto(state: TurnState) -> Command:
        return Command(update=fallback(state), goto="send")

    graph = seeded_graph(overrides=revise_overrides(fallback=fallback_with_hidden_goto))
    assert path_violations(graph) == []
    _, events = await ran_nodes(graph, f"hi {verdicts_marker('FALLBACK')}")
    assert transition_violations(graph, events)
