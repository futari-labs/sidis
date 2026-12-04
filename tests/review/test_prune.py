import asyncio

import psycopg
from sqlalchemy import func, select

from sidis.admin.enrol import Enrolment
from sidis.db.models import ConversationTurn
from sidis.review.prune import Candidate, CheckpointPruner, Outcome
from tests.conftest import TEST_DB
from tests.review.conftest import Rig, checkpoint_rows, checkpoint_threads, learner_table_counts


def candidate_for(thread_id: str) -> Candidate:
    with psycopg.connect(f"dbname={TEST_DB}", autocommit=True) as conn:
        row = conn.execute(
            "SELECT max(checkpoint_id) FROM langgraph.checkpoints WHERE thread_id = %s",
            (thread_id,),
        ).fetchone()
    assert row is not None
    return Candidate(thread_id, row[0])


async def test_prunes_finished_thread_and_leaves_learner_tables(rig: Rig) -> None:
    learner = await rig.enrol()
    await rig.run_turn(learner, 1)
    assert learner.learner_key in checkpoint_threads()
    learner_rows = learner_table_counts()

    report = await rig.pruner.run()

    assert report.counts == {Outcome.PRUNED: 1}
    assert checkpoint_rows() == {"checkpoints": 0, "checkpoint_blobs": 0, "checkpoint_writes": 0}
    assert learner_table_counts() == learner_rows


async def test_second_run_deletes_nothing(rig: Rig) -> None:
    for update_id in (1, 2):
        await rig.run_turn(await rig.enrol(), update_id)
    await rig.pruner.run()
    assert checkpoint_rows() == {"checkpoints": 0, "checkpoint_blobs": 0, "checkpoint_writes": 0}
    learner_rows = learner_table_counts()

    report = await rig.pruner.run()

    assert report.counts == {}
    assert checkpoint_rows() == {"checkpoints": 0, "checkpoint_blobs": 0, "checkpoint_writes": 0}
    assert learner_table_counts() == learner_rows


async def test_keeps_thread_held_mid_run_and_prunes_the_rest(rig: Rig) -> None:
    held, done = await rig.enrol(), await rig.enrol()
    await rig.run_turn(done, 1)
    await rig.hold_turn(held, 2)

    report = await rig.pruner.run()

    assert report.counts == {Outcome.PRUNED: 1, Outcome.KEPT_PENDING: 1}
    assert checkpoint_threads() == {held.learner_key}


async def test_keeps_finished_thread_of_learner_with_inbox_entry(rig: Rig) -> None:
    learner = await rig.enrol()
    await rig.run_turn(learner, 1)
    await rig.add_inbox(learner, 1)
    before = checkpoint_rows()

    report = await rig.pruner.run()

    assert report.counts == {Outcome.KEPT_INBOX: 1}
    assert checkpoint_rows() == before


async def test_keeps_thread_younger_than_min_age(rig: Rig) -> None:
    learner = await rig.enrol()
    await rig.run_turn(learner, 1)
    young = CheckpointPruner(rig.pruner._graph, rig.pruner._pool, rig.inbox, 3600)

    report = await young.run()

    assert report.counts == {Outcome.KEPT_RECENT: 1}
    assert learner.learner_key in checkpoint_threads()


async def test_inbox_entry_added_between_check_and_delete_keeps_checkpoints(rig: Rig) -> None:
    learner = await rig.enrol()
    await rig.run_turn(learner, 1)
    candidate = candidate_for(learner.learner_key)
    assert await rig.pruner.check(candidate) is Outcome.PRUNED
    before = checkpoint_rows()

    await rig.add_inbox(learner, 2)

    assert await rig.pruner.delete(candidate) is Outcome.KEPT_INBOX
    assert checkpoint_rows() == before


async def test_turn_started_between_check_and_delete_keeps_checkpoints(rig: Rig) -> None:
    learner = await rig.enrol()
    await rig.run_turn(learner, 1)
    candidate = candidate_for(learner.learner_key)
    assert await rig.pruner.check(candidate) is Outcome.PRUNED

    await rig.hold_turn(learner, 2)
    before = checkpoint_rows()

    assert await rig.pruner.delete(candidate) is Outcome.KEPT_CHANGED
    assert checkpoint_rows() == before


async def test_pruning_while_turns_run_neither_deadlocks_nor_breaks_turns(rig: Rig) -> None:
    learners = [await rig.enrol() for _ in range(6)]
    stop = asyncio.Event()

    async def prune_loop() -> None:
        while not stop.is_set():
            await rig.pruner.run()

    async def two_turns(learner: Enrolment) -> None:
        for update_id in (1, 2):
            await rig.run_turn(learner, update_id)

    pruning = asyncio.create_task(prune_loop())
    try:
        await asyncio.wait_for(asyncio.gather(*(two_turns(learner) for learner in learners)), 30)
    finally:
        stop.set()
        await pruning
    async with rig.sessions() as session:
        turns = await session.scalar(select(func.count()).select_from(ConversationTurn))
    assert turns == 24
