import logging
from dataclasses import dataclass
from enum import StrEnum

from langgraph.pregel import Pregel
from psycopg_pool import AsyncConnectionPool

from sidis.gateway.inbox import Inbox
from sidis.gateway.recovery import ThreadView

log = logging.getLogger(__name__)

CHECKPOINT_TABLES = ("checkpoint_blobs", "checkpoint_writes", "checkpoints")
LOCK_TIMEOUT = "2s"

THREADS_SQL = """
SELECT thread_id,
       max(checkpoint_id) AS latest,
       max((checkpoint ->> 'ts')::timestamptz) < now() - make_interval(secs => %s) AS old
FROM checkpoints
GROUP BY thread_id
ORDER BY thread_id
"""


class Outcome(StrEnum):
    PRUNED = "pruned"
    KEPT_RECENT = "kept_recent"
    KEPT_INBOX = "kept_inbox"
    KEPT_PENDING = "kept_pending"
    KEPT_CHANGED = "kept_changed"
    KEPT_BUSY = "kept_busy"


@dataclass(frozen=True)
class Candidate:
    thread_id: str
    latest_checkpoint_id: str


@dataclass(frozen=True)
class PruneReport:
    counts: dict[Outcome, int]

    def __str__(self) -> str:
        return " ".join(f"{o.value}={self.counts.get(o, 0)}" for o in Outcome)


class CheckpointPruner:
    """Deletes the checkpoints of finished threads so the checkpointer holds in-flight turns only.

    A thread is prunable when its last run ended more than `min_age_seconds` ago, its learner's
    inbox is empty, and its state has an empty `next`. Those are the threads crash recovery
    never reads. `delete` re-checks under a table lock, so a turn that starts after `check`
    keeps its checkpoints.
    """

    def __init__(
        self, graph: Pregel, pool: AsyncConnectionPool, inbox: Inbox, min_age_seconds: int
    ) -> None:
        self._graph = graph
        self._pool = pool
        self._inbox = inbox
        self._min_age_seconds = min_age_seconds

    async def run(self) -> PruneReport:
        async with self._pool.connection() as conn:
            cursor = await conn.execute(THREADS_SQL, (self._min_age_seconds,))
            threads = await cursor.fetchall()
        counts: dict[Outcome, int] = {}
        for row in threads:
            candidate = Candidate(row["thread_id"], row["latest"])
            outcome = await self.check(candidate) if row["old"] else Outcome.KEPT_RECENT
            if outcome is Outcome.PRUNED:
                outcome = await self.delete(candidate)
            counts[outcome] = counts.get(outcome, 0) + 1
        return PruneReport(counts)

    async def check(self, candidate: Candidate) -> Outcome:
        if await self._inbox.head(candidate.thread_id) is not None:
            return Outcome.KEPT_INBOX
        config = {"configurable": {"thread_id": candidate.thread_id}}
        if ThreadView.from_snapshot(await self._graph.aget_state(config)).next:
            return Outcome.KEPT_PENDING
        return Outcome.PRUNED

    async def delete(self, candidate: Candidate) -> Outcome:
        """Delete one thread unless something changed since `check` looked at it.

        The table lock holds back a turn's checkpoint insert while the re-check and the delete
        run. That insert then finds no state, which recovery reads as Start.
        """
        try:
            async with self._pool.connection() as conn, conn.transaction():
                await conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                await conn.execute(
                    f"LOCK TABLE {', '.join(CHECKPOINT_TABLES)} IN SHARE ROW EXCLUSIVE MODE"
                )
                cursor = await conn.execute(
                    "SELECT max(checkpoint_id) AS latest FROM checkpoints WHERE thread_id = %s",
                    (candidate.thread_id,),
                )
                row = await cursor.fetchone()
                if row is None or row["latest"] != candidate.latest_checkpoint_id:
                    return Outcome.KEPT_CHANGED
                if await self._inbox.head(candidate.thread_id) is not None:
                    return Outcome.KEPT_INBOX
                for table in CHECKPOINT_TABLES:
                    await conn.execute(
                        f"DELETE FROM {table} WHERE thread_id = %s", (candidate.thread_id,)
                    )
        except Exception:
            log.exception("prune of one thread failed; it keeps its checkpoints")
            return Outcome.KEPT_BUSY
        log.info("pruned checkpoints learner=%s", candidate.thread_id)
        return Outcome.PRUNED
