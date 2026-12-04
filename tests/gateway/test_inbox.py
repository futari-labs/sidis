import redis.asyncio as aioredis

from sidis.gateway.inbox import Inbox, InboxEntry
from tests.conftest import REDIS_PREFIX


def entry(update_id: int, text: str = "hi") -> InboxEntry:
    return InboxEntry(update_id, text, "2026-01-01T00:00:00+00:00")


async def test_receipt_twice_appends_one_entry(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX)
    assert await inbox.receive("syn_a", entry(1)) is True
    assert await inbox.receive("syn_a", entry(1)) is False
    assert await inbox.entries("syn_a") == [entry(1)]
    assert await inbox.learners() == ["syn_a"]
    assert 0 < await redis_client.ttl(f"{REDIS_PREFIX}seen:1") <= 24 * 3600


async def test_inbox_is_ordered_and_ack_is_idempotent(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX)
    for update_id in (1, 2, 3):
        await inbox.receive("syn_a", entry(update_id))
    assert (await inbox.head("syn_a")) == entry(1)
    await inbox.ack("syn_a", 1)
    await inbox.ack("syn_a", 1)
    assert [e.update_id for e in await inbox.entries("syn_a")] == [2, 3]
    await inbox.ack("syn_a", 2)
    await inbox.ack("syn_a", 3)
    assert await inbox.head("syn_a") is None
    assert await inbox.learners() == []
