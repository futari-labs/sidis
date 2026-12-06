import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

from sidis.gateway.inbox import Inbox, InboxEntry

log = logging.getLogger(__name__)

RunTurn = Callable[[str, InboxEntry], Awaitable[None]]
Abandon = Callable[[str, InboxEntry], Awaitable[None]]
DEFAULT_BACKOFF: tuple[float, ...] = (1.0, 2.0, 4.0)
ERROR_BACKOFF_CEILING_FACTOR = 60


class Workers:
    """One task per learner drains the inbox in order.

    A failed turn is retried after each delay in `retry_backoff`, then abandoned. The attempt
    count lives in Redis (`Inbox.begin_attempt`), so a restart continues it. `abandon` gives up on
    a turn and defaults to acking it. The gateway passes `TurnRunner.abandon`, which commits a
    pending escalation first. An error anywhere in the loop, an abandon that keeps failing
    included, is logged at ERROR with the learner and head update, backed off and retried. The
    entry stays queued, so a distress escalation is never dropped. The backoff doubles with each
    consecutive error up to `ERROR_BACKOFF_CEILING_FACTOR` times `error_backoff`, and resets once
    the loop makes progress.
    """

    def __init__(
        self,
        inbox: Inbox,
        run_turn: RunTurn,
        max_concurrent: int,
        retry_backoff: Sequence[float] = DEFAULT_BACKOFF,
        error_backoff: float = 1.0,
        abandon: Abandon | None = None,
    ) -> None:
        self._inbox = inbox
        self._abandon = abandon or inbox.abandon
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
        errors = 0
        while True:
            await wakeup.wait()
            wakeup.clear()
            head: InboxEntry | None = None
            try:
                while True:
                    head = None
                    head = await self._inbox.head(learner_key)
                    if head is None:
                        break
                    await self._attempt(learner_key, head)
                    errors = 0
            except Exception as error:
                log.exception(
                    "worker error learner=%s update_id=%s error=%s",
                    learner_key,
                    head.update_id if head else "-",
                    type(error).__name__,
                )
                ceiling = self._error_backoff * ERROR_BACKOFF_CEILING_FACTOR
                await asyncio.sleep(min(self._error_backoff * 2**errors, ceiling))
                errors = min(errors + 1, 16)
                wakeup.set()

    async def _attempt(self, learner_key: str, entry: InboxEntry) -> None:
        attempts = await self._inbox.attempts(entry.update_id)
        if attempts >= self._max_attempts:
            await self._abandon(learner_key, entry)
            return
        if attempts:
            await asyncio.sleep(self._retry_backoff[attempts - 1])
        async with self._slots:
            await self._inbox.begin_attempt(entry.update_id)
            try:
                await self._run_turn(learner_key, entry)
            except Exception as error:
                log.exception("turn failed learner=%s update_id=%s", learner_key, entry.update_id)
                await self._inbox.record_error(entry.update_id, type(error).__name__)
                if await self._inbox.attempts(entry.update_id) >= self._max_attempts:
                    await self._abandon(learner_key, entry)

    async def close(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
