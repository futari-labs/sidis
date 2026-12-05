import logging
from datetime import UTC, datetime

from langgraph.pregel import Pregel
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.crashpoints import crashpoint
from sidis.gateway.consent import has_active_consent
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.recovery import Complete, Resume, Start, ThreadView, recover
from sidis.gateway.whitelist import Refusal
from sidis.observability import learner_scope, turn_metadata

log = logging.getLogger(__name__)


class TurnRunner:
    def __init__(self, graph: Pregel, inbox: Inbox, sessions: async_sessionmaker) -> None:
        self._graph = graph
        self._inbox = inbox
        self._sessions = sessions

    async def run(self, learner_key: str, entry: InboxEntry, origin: str = "worker") -> None:
        config = {
            "configurable": {"thread_id": learner_key},
            "metadata": turn_metadata(learner_key, entry.update_id),
        }
        decision = recover(entry, ThreadView.from_snapshot(await self._graph.aget_state(config)))
        log.info(
            "decision=%s learner=%s update_id=%s origin=%s",
            type(decision).__name__,
            learner_key,
            entry.update_id,
            origin,
        )
        if isinstance(decision, Start) and not await has_active_consent(
            self._sessions, learner_key, datetime.now(UTC)
        ):
            # Consent was withdrawn after this entry was queued. A turn already running finishes.
            log.info(
                "refused %s learner=%s update_id=%s",
                Refusal.NO_CONSENT,
                learner_key,
                entry.update_id,
            )
            await self._inbox.ack(learner_key, entry.update_id)
            return
        if not isinstance(decision, Complete):
            graph_input = (
                None
                if isinstance(decision, Resume)
                else {"learner_key": learner_key, "update_id": entry.update_id, "text": entry.text}
            )
            with learner_scope(learner_key):
                async for update in self._graph.astream(
                    graph_input, config, stream_mode="updates", durability="sync"
                ):
                    for node in update:
                        log.info(
                            "node=%s learner=%s update_id=%s", node, learner_key, entry.update_id
                        )
        crashpoint("before_inbox_ack", entry.update_id)
        await self._inbox.ack(learner_key, entry.update_id)

    async def recover_all(self) -> None:
        for learner_key in await self._inbox.learners():
            entry = await self._inbox.head(learner_key)
            if entry is None:
                continue
            try:
                await self.run(learner_key, entry, origin="startup")
            except Exception:
                log.exception(
                    "recovery failed learner=%s update_id=%s", learner_key, entry.update_id
                )
