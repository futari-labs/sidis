import asyncio

from sidis.review.prune import Outcome, PruneReport
from sidis.review.scheduler import start_scheduler


class FakePruner:
    def __init__(self, fail_first: bool = False) -> None:
        self.runs = 0
        self.fail_first = fail_first

    async def run(self) -> PruneReport:
        self.runs += 1
        if self.fail_first and self.runs == 1:
            raise RuntimeError("boom")
        return PruneReport({Outcome.PRUNED: 0})


async def test_runs_once_before_returning_then_on_interval() -> None:
    pruner = FakePruner()
    scheduler = await start_scheduler(pruner, 0.2)  # type: ignore[arg-type]
    try:
        assert pruner.runs == 1
        await asyncio.sleep(0.7)
        assert pruner.runs >= 3
    finally:
        scheduler.shutdown(wait=False)


async def test_a_failing_run_does_not_stop_the_job() -> None:
    pruner = FakePruner(fail_first=True)
    scheduler = await start_scheduler(pruner, 0.2)  # type: ignore[arg-type]
    try:
        await asyncio.sleep(0.5)
        assert pruner.runs >= 2
    finally:
        scheduler.shutdown(wait=False)
