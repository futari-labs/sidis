import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from sidis.review.prune import CheckpointPruner

log = logging.getLogger(__name__)

PRUNE_JOB_ID = "prune_checkpoints"


async def prune_once(pruner: CheckpointPruner) -> None:
    try:
        report = await pruner.run()
    except Exception:
        log.exception("checkpoint prune failed")
        return
    log.info("checkpoint prune %s", report)


async def start_scheduler(pruner: CheckpointPruner, interval_seconds: float) -> AsyncIOScheduler:
    """Prune once, then every interval. The first pass runs before crash recovery."""
    await prune_once(pruner)
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        prune_once,
        "interval",
        args=[pruner],
        seconds=interval_seconds,
        id=PRUNE_JOB_ID,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    return scheduler
