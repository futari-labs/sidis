import asyncio
import logging
from collections.abc import Awaitable, Callable

from sidis.gateway.inbox import Inbox, InboxEntry

log = logging.getLogger(__name__)

RunTurn = Callable[[str, InboxEntry], Awaitable[None]]


class Workers:
    def __init__(self, inbox: Inbox, run_turn: RunTurn, max_concurrent: int) -> None:
        self._inbox = inbox
        self._run_turn = run_turn
        self._slots = asyncio.Semaphore(max_concurrent)
        self._wakeups: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def notify(self, learner_key: str) -> None:
        if learner_key not in self._tasks:
            self._wakeups[learner_key] = asyncio.Event()
            self._tasks[learner_key] = asyncio.create_task(self._work(learner_key))
        self._wakeups[learner_key].set()

    async def _work(self, learner_key: str) -> None:
        wakeup = self._wakeups[learner_key]
        while True:
            await wakeup.wait()
            wakeup.clear()
            while (entry := await self._inbox.head(learner_key)) is not None:
                async with self._slots:
                    try:
                        await self._run_turn(learner_key, entry)
                    except Exception:
                        log.exception(
                            "turn failed learner=%s update_id=%s", learner_key, entry.update_id
                        )
                        break

    async def close(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
