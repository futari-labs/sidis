import logging

from langgraph.pregel import Pregel

from sidis.crashpoints import crashpoint
from sidis.gateway.inbox import Inbox, InboxEntry

log = logging.getLogger(__name__)


class TurnRunner:
    def __init__(self, graph: Pregel, inbox: Inbox) -> None:
        self._graph = graph
        self._inbox = inbox

    async def run(self, learner_key: str, entry: InboxEntry) -> None:
        config = {"configurable": {"thread_id": learner_key}}
        state = {"learner_key": learner_key, "update_id": entry.update_id, "text": entry.text}
        async for update in self._graph.astream(
            state, config, stream_mode="updates", durability="sync"
        ):
            for node in update:
                log.info("node=%s learner=%s update_id=%s", node, learner_key, entry.update_id)
        crashpoint("before_inbox_ack", entry.update_id)
        await self._inbox.ack(learner_key, entry.update_id)
