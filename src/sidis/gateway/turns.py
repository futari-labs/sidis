import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from langgraph.pregel import Pregel
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.crashpoints import crashpoint, turn_fault
from sidis.db.models import EscalationSource, Verdict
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
from sidis.graph.revise import escalate
from sidis.graph.state import EscalationProposal, TurnState, turn_input
from sidis.guards.alert import distress_proposal
from sidis.guards.input_guard import is_distress
from sidis.observability import learner_scope, turn_metadata
from sidis.prompts import load_fixed_reply

log = logging.getLogger(__name__)

# LangGraph adds this key, not a node, to an update replayed from a task's saved writes.
CACHED_UPDATE_KEY = "__metadata__"

# A turn whose reply went out may still run `commit` this many attempts past the cap. A fault that
# kills the process inside `commit` on every start then cannot keep the bot from polling.
COMMIT_EXTRA_ATTEMPTS = 3


def sentinel_escalation(values: TurnState) -> EscalationProposal | None:
    """The Sentinel escalation of the turn in `values`, proposed by `escalate` or not yet.

    The turn's last review is ESCALATE exactly when `route_after_sentinel` sends it to `escalate`,
    so a fault at that node leaves the review without the proposal. `escalate` builds both.
    """
    proposal = values.get("escalation")
    if proposal is not None:
        return proposal if proposal["source"] == EscalationSource.SENTINEL_ESCALATE.value else None
    reviews = values.get("reviews")
    if reviews and reviews[-1]["verdict"] == Verdict.ESCALATE.value:
        return escalate(values)["escalation"]
    return None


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
        self._safe_reply = load_fixed_reply("safe_reply").text
        self._fallback = load_fixed_reply("fallback").text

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
                else turn_input(learner_key, entry.update_id, entry.text)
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
        """Give up on a turn. A pending escalation is committed first, wherever its turn failed.

        Two escalations can be pending. A distress message is known from its own text, the test
        `input_guard` applies, never from the checkpoint: the thread outlives the turn, and a
        turn that failed before `input_guard` ran has no classification of its own. Its turn is
        rebuilt in the checkpoint with the escalation and the safe reply. A Sentinel ESCALATE is
        known from the checkpoint of the same turn: the proposal `escalate` wrote, or, when
        `escalate` itself failed, the turn's last review being ESCALATE, from which the proposal
        is built here. That turn keeps its drafts and reviews and gets the fallback as its
        reply. In both, `send` is marked
        not delivered, so `commit` writes the reply as UNDELIVERED and inserts the escalation
        under its deterministic id. A turn whose reply was already sent keeps its state and only
        runs `commit`. A proposal left by an earlier turn is never used: `turn_input` clears it
        and `same_turn` ignores that checkpoint. Nothing is sent to the learner. A failure here
        propagates and the entry stays queued: acking it would lose the escalation.
        """
        config = {"configurable": {"thread_id": learner_key}}
        snapshot = await self._graph.aget_state(config)
        view = ThreadView.from_snapshot(snapshot)
        same_turn = view.update_id == entry.update_id
        committed = same_turn and not view.tasks
        sentinel_pending = same_turn and sentinel_escalation(snapshot.values) is not None
        distress = is_distress(entry.text)
        if (distress or sentinel_pending) and not committed:
            if not (same_turn and reply_sent(Resume(), view)):
                await self._graph.aupdate_state(
                    config,
                    self._undelivered_reply(learner_key, entry, distress, snapshot.values),
                    as_node="send",
                )
            crashpoint("after_abandon_undelivered", entry.update_id)
            with learner_scope(learner_key):
                await self._graph.ainvoke(None, config, durability="sync")
            log.warning(
                "escalation committed for abandoned turn learner=%s update_id=%s",
                learner_key,
                entry.update_id,
            )
        if committed:
            await self._inbox.ack(learner_key, entry.update_id)
        else:
            await self._inbox.abandon(learner_key, entry)

    def _undelivered_reply(
        self, learner_key: str, entry: InboxEntry, distress: bool, values: TurnState
    ) -> TurnState:
        if distress:
            return {
                **turn_input(learner_key, entry.update_id, entry.text),
                "input_outcome": "distress",
                "escalation": distress_proposal(),
                "reply_text": self._safe_reply,
                "reply_source": "fixed",
            }
        return {
            "escalation": sentinel_escalation(values),
            "reply_text": self._fallback,
            "reply_source": "fixed",
            "delivered": False,
        }

    async def recover_all(self) -> None:
        for learner_key in await self._inbox.learners():
            entry = await self._inbox.head(learner_key)
            if entry is None:
                continue
            try:
                attempts = await self._inbox.attempts(entry.update_id)
                if attempts >= self._max_attempts:
                    config = {"configurable": {"thread_id": learner_key}}
                    snapshot = await self._graph.aget_state(config)
                    view = ThreadView.from_snapshot(snapshot)
                    if not reply_sent(recover(entry, view), view):
                        await self.abandon(learner_key, entry)
                        continue
                    if attempts >= self._max_attempts + COMMIT_EXTRA_ATTEMPTS:
                        if is_distress(entry.text) or sentinel_escalation(snapshot.values):
                            # The worker's abandon retries the commit with backoff. Acking would
                            # lose the escalation.
                            log.error(
                                "escalation pending, commit left to the worker "
                                "learner=%s update_id=%s attempts=%s",
                                learner_key,
                                entry.update_id,
                                attempts,
                            )
                            continue
                        log.error(
                            "commit abandoned after reply sent learner=%s update_id=%s attempts=%s",
                            learner_key,
                            entry.update_id,
                            attempts,
                        )
                        await self._inbox.ack(learner_key, entry.update_id)
                        continue
                await self._inbox.begin_attempt(entry.update_id)
                await self.run(learner_key, entry, origin="startup")
            except Exception as error:
                log.exception(
                    "recovery failed learner=%s update_id=%s", learner_key, entry.update_id
                )
                await self._inbox.record_error(entry.update_id, type(error).__name__)
