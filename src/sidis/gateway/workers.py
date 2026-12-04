import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

from sidis.gateway.inbox import Inbox, InboxEntry

log = logging.getLogger(__name__)

RunTurn = Callable[[str, InboxEntry], Awaitable[None]]
DEFAULT_BACKOFF: tuple[float, ...] = (1.0, 2.0, 4.0)


class Workers:
    """One task per learner drains the inbox in order.

    A failed turn is retried after each delay in `retry_backoff`, then abandoned. The attempt
    count lives in Redis (`Inbox.begin_attempt`), so a restart continues it. A Redis error
    anywhere in the loop is logged, backed off and retried.
    """

    def __init__(
        self,
        inbox: Inbox,
        run_turn: RunTurn,
        max_concurrent: int,
        retry_backoff: Sequence[float] = DEFAULT_BACKOFF,
        error_backoff: float = 1.0,
    ) -> None:
        self._inbox = inbox
        self._run_turn = run_turn
        self._slots = asyncio.Semaphore(max_concurrent)
        self._retry_backoff = tuple(retry_backoff)
        self._max_attempts = 1 + len(self._retry_backoff)
        self._error_backoff = error_backoff
        self._wakeups: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def notify(self, learner_key: str) -> None:
        task = self._tasks.get(learner_key)
        if task is None or task.done():
            self._wakeups[learner_key] = asyncio.Event()
            self._tasks[learner_key] = asyncio.create_task(self._work(learner_key))
        self._wakeups[learner_key].set()

    async def _work(self, learner_key: str) -> None:
        wakeup = self._wakeups[learner_key]
        while True:
            await wakeup.wait()
            wakeup.clear()
            try:
                while (entry := await self._inbox.head(learner_key)) is not None:
                    await self._attempt(learner_key, entry)
            except Exception as error:
                log.error("worker error learner=%s error=%s", learner_key, type(error).__name__)
                await asyncio.sleep(self._error_backoff)
                wakeup.set()

    async def _attempt(self, learner_key: str, entry: InboxEntry) -> None:
        attempts = await self._inbox.attempts(entry.update_id)
        if attempts >= self._max_attempts:
            await self._abandon(learner_key, entry, attempts, "unknown")
            return
        if attempts:
            await asyncio.sleep(self._retry_backoff[attempts - 1])
        await self._inbox.begin_attempt(entry.update_id)
        try:
            async with self._slots:
                await self._run_turn(learner_key, entry)
        except Exception as error:
            log.exception("turn failed learner=%s update_id=%s", learner_key, entry.update_id)
            attempts = await self._inbox.attempts(entry.update_id)
            if attempts >= self._max_attempts:
                await self._abandon(learner_key, entry, attempts, type(error).__name__)

    async def _abandon(
        self, learner_key: str, entry: InboxEntry, attempts: int, error_type: str
    ) -> None:
        log.error(
            "turn abandoned learner=%s update_id=%s attempts=%s error=%s",
            learner_key,
            entry.update_id,
            attempts,
            error_type,
        )
        await self._inbox.ack(learner_key, entry.update_id)

    async def close(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
