from dataclasses import dataclass

from langgraph.types import StateSnapshot

from sidis.gateway.inbox import InboxEntry


@dataclass(frozen=True)
class Resume:
    pass


@dataclass(frozen=True)
class Start:
    pass


@dataclass(frozen=True)
class Complete:
    pass


Decision = Resume | Start | Complete


@dataclass(frozen=True)
class ThreadView:
    update_id: int | None
    next: tuple[str, ...]

    @classmethod
    def from_snapshot(cls, snapshot: StateSnapshot) -> "ThreadView":
        return cls(update_id=snapshot.values.get("update_id"), next=tuple(snapshot.next))


def recover(head: InboxEntry, state: ThreadView | None) -> Decision:
    if state is None or state.update_id != head.update_id:
        return Start()
    return Resume() if state.next else Complete()
