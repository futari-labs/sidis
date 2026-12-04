import logging
from collections.abc import Awaitable, Callable

from langgraph.pregel import Pregel

from sidis.crashpoints import crashpoint, turn_fault
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.recovery import Complete, Resume, ThreadView, recover, reply_pending

log = logging.getLogger(__name__)


class TurnRunner:
    def __init__(
        self, graph: Pregel, inbox: Inbox, typing: Callable[[str], Awaitable[None]]
    ) -> None:
        self._graph = graph
        self._inbox = inbox
        self._typing = typing

    async def run(self, learner_key: str, entry: InboxEntry, origin: str = "worker") -> None:
        config = {"configurable": {"thread_id": learner_key}}
        view = ThreadView.from_snapshot(await self._graph.aget_state(config))
        decision = recover(entry, view)
        attempt = await self._inbox.attempts(entry.update_id)
        log.info(
            "decision=%s learner=%s update_id=%s origin=%s attempt=%s",
            type(decision).__name__,
            learner_key,
            entry.update_id,
            origin,
            attempt,
        )
        if origin == "startup" and reply_pending(decision, view):
            await self._typing(learner_key)
        if not isinstance(decision, Complete):
            graph_input = (
                None
                if isinstance(decision, Resume)
                else {"learner_key": learner_key, "update_id": entry.update_id, "text": entry.text}
            )
            first = True
            async for update in self._graph.astream(
                graph_input, config, stream_mode="updates", durability="sync"
            ):
                for node in update:
                    log.info("node=%s learner=%s update_id=%s", node, learner_key, entry.update_id)
                if first:
                    turn_fault(entry.update_id, attempt)
                    first = False
        crashpoint("before_inbox_ack", entry.update_id)
        await self._inbox.ack(learner_key, entry.update_id)

    async def recover_all(self) -> None:
        for learner_key in await self._inbox.learners():
            entry = await self._inbox.head(learner_key)
            if entry is None:
                continue
            try:
                await self._inbox.begin_attempt(entry.update_id)
                await self.run(learner_key, entry, origin="startup")
            except Exception:
                log.exception(
                    "recovery failed learner=%s update_id=%s", learner_key, entry.update_id
                )
