import asyncio
import logging
from dataclasses import dataclass
from enum import StrEnum

from psycopg.errors import LockNotAvailable
from psycopg_pool import AsyncConnectionPool

from sidis.gateway.inbox import Inbox

log = logging.getLogger(__name__)

CHECKPOINT_TABLES = ("checkpoint_blobs", "checkpoint_writes", "checkpoints")
LOCK_TIMEOUT = "100ms"
STATEMENT_TIMEOUT = "2s"
INBOX_RECHECK_TIMEOUT_SECONDS = 0.5

THREADS_SQL = """
SELECT thread_id,
       max(checkpoint_id) AS latest,
       max((checkpoint ->> 'ts')::timestamptz) < now() - make_interval(secs => %s) AS old
FROM checkpoints
GROUP BY thread_id
ORDER BY thread_id
"""


class LockBusy(Exception):
    """Another session holds a conflicting lock on a checkpoint table."""


class Outcome(StrEnum):
    PRUNED = "pruned"
    KEPT_RECENT = "kept_recent"
    KEPT_INBOX = "kept_inbox"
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

    A thread is prunable when its last checkpoint is older than `min_age_seconds` and its
    learner's inbox is empty. Recovery reads a thread's state only when the inbox head has the
    same update_id, and an inbox entry lives until after `commit`, so an empty inbox means no
    turn needs the thread, whatever its `next`. That includes a turn abandoned mid-graph.
    `delete` re-checks under a table lock, so a turn that starts after `check` keeps its
    checkpoints.
    """

    def __init__(self, pool: AsyncConnectionPool, inbox: Inbox, min_age_seconds: int) -> None:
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
                try:
                    outcome = await self.delete(candidate)
                except LockBusy:
                    log.warning("checkpoint tables are locked; ending this prune pass")
                    counts[Outcome.KEPT_BUSY] = counts.get(Outcome.KEPT_BUSY, 0) + 1
                    break
            counts[outcome] = counts.get(outcome, 0) + 1
        return PruneReport(counts)

    async def check(self, candidate: Candidate) -> Outcome:
        if await self._inbox.head(candidate.thread_id) is not None:
            return Outcome.KEPT_INBOX
        return Outcome.PRUNED

    async def delete(self, candidate: Candidate) -> Outcome:
        """Delete one thread unless something changed since `check` looked at it.

        The table lock holds back every turn's checkpoint insert, so the whole locked section is
        bounded: `statement_timeout` for each statement and a short timeout on the inbox re-check.
        Any timeout rolls back, releases the lock and returns `KEPT_BUSY`.

        Waiting for the lock is bounded by `LOCK_TIMEOUT`, because the pending request already
        queues every turn's insert behind it while autovacuum or ANALYZE holds the table. A lock
        timeout raises `LockBusy` so `run` ends the pass instead of waiting again for the next
        thread.

        A turn whose insert waits on the lock may write a checkpoint whose parent was just
        deleted, with earlier list-channel blobs missing. That is harmless today because
        `input_guard` and `load_state` reset the per-turn channels at the start of every turn.
        """
        try:
            async with self._pool.connection() as conn, conn.transaction():
                await conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                await conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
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
                head = await asyncio.wait_for(
                    self._inbox.head(candidate.thread_id), INBOX_RECHECK_TIMEOUT_SECONDS
                )
                if head is not None:
                    return Outcome.KEPT_INBOX
                for table in CHECKPOINT_TABLES:
                    await conn.execute(
                        f"DELETE FROM {table} WHERE thread_id = %s", (candidate.thread_id,)
                    )
        except LockNotAvailable as exc:
            raise LockBusy from exc
        except Exception:
            log.exception("prune of one thread failed; it keeps its checkpoints")
            return Outcome.KEPT_BUSY
        log.info("pruned checkpoints learner=%s", candidate.thread_id)
        return Outcome.PRUNED
