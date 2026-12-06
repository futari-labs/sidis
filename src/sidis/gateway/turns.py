import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from langgraph.pregel import Pregel
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.crashpoints import crashpoint, turn_fault
from sidis.gateway.consent import has_active_consent
from sidis.gateway.inbox import Inbox, InboxEntry
from sidis.gateway.recovery import (
    Complete,
    Resume,
    Start,
    ThreadView,
    recover,
    reply_pending,
    reply_sent,
)
from sidis.gateway.whitelist import Refusal
from sidis.observability import learner_scope, turn_metadata

log = logging.getLogger(__name__)

# LangGraph adds this key, not a node, to an update replayed from a task's saved writes.
CACHED_UPDATE_KEY = "__metadata__"


class TurnRunner:
    def __init__(
        self,
        graph: Pregel,
        inbox: Inbox,
        sessions: async_sessionmaker,
        typing: Callable[[str], Awaitable[None]],
        max_attempts: int,
    ) -> None:
        self._graph = graph
        self._inbox = inbox
        self._sessions = sessions
        self._typing = typing
        self._max_attempts = max_attempts

    async def run(self, learner_key: str, entry: InboxEntry, origin: str = "worker") -> None:
        config = {
            "configurable": {"thread_id": learner_key},
            "metadata": turn_metadata(learner_key, entry.update_id),
        }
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
        if origin == "startup" and reply_pending(decision, view):
            await self._typing(learner_key)
        if not isinstance(decision, Complete):
            graph_input = (
                None
                if isinstance(decision, Resume)
                else {"learner_key": learner_key, "update_id": entry.update_id, "text": entry.text}
            )
            with learner_scope(learner_key):
                async for mode, chunk in self._graph.astream(
                    graph_input, config, stream_mode=["updates", "tasks"], durability="sync"
                ):
                    if mode == "tasks" and "result" not in chunk:
                        turn_fault(entry.update_id, attempt, chunk["name"])
                    elif mode == "updates":
                        for node in (name for name in chunk if name != CACHED_UPDATE_KEY):
                            log.info(
                                "node=%s learner=%s update_id=%s",
                                node,
                                learner_key,
                                entry.update_id,
                            )
        crashpoint("before_inbox_ack", entry.update_id)
        await self._inbox.ack(learner_key, entry.update_id)

    async def abandon(self, learner_key: str, entry: InboxEntry) -> None:
        """Give up on a turn. A turn that holds a distress escalation is committed first.

        The proposal lives only in the checkpoint until `commit` inserts it. If the reply could
        not be delivered, `send` is marked not delivered so `commit` writes the turn as
        UNDELIVERED and inserts the escalation under its deterministic id. A failure here
        propagates and the entry stays queued: acking it would lose the escalation.
        """
        config = {"configurable": {"thread_id": learner_key}}
        snapshot = await self._graph.aget_state(config)
        view = ThreadView.from_snapshot(snapshot)
        owes_escalation = (
            view.update_id == entry.update_id
            and bool(view.tasks)
            and snapshot.values.get("escalation") is not None
        )
        if owes_escalation:
            if not reply_sent(Resume(), view):
                await self._graph.aupdate_state(config, {"delivered": False}, as_node="send")
            crashpoint("after_abandon_undelivered", entry.update_id)
            with learner_scope(learner_key):
                await self._graph.ainvoke(None, config, durability="sync")
            log.warning(
                "escalation committed for abandoned turn learner=%s update_id=%s",
                learner_key,
                entry.update_id,
            )
        await self._inbox.abandon(learner_key, entry)

    async def recover_all(self) -> None:
        for learner_key in await self._inbox.learners():
            entry = await self._inbox.head(learner_key)
            if entry is None:
                continue
            try:
                if await self._inbox.attempts(entry.update_id) >= self._max_attempts:
                    config = {"configurable": {"thread_id": learner_key}}
                    view = ThreadView.from_snapshot(await self._graph.aget_state(config))
                    if not reply_sent(recover(entry, view), view):
                        await self.abandon(learner_key, entry)
                        continue
                await self._inbox.begin_attempt(entry.update_id)
                await self.run(learner_key, entry, origin="startup")
            except Exception as error:
                log.exception(
                    "recovery failed learner=%s update_id=%s", learner_key, entry.update_id
                )
                await self._inbox.record_error(entry.update_id, type(error).__name__)
