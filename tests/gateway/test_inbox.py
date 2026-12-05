import redis.asyncio as aioredis

from sidis.gateway.inbox import Inbox, InboxEntry, Receipt
from tests.conftest import REDIS_PREFIX


def entry(update_id: int, text: str = "hi") -> InboxEntry:
    return InboxEntry(update_id, text, "2026-01-01T00:00:00+00:00")


async def test_receipt_twice_appends_one_entry(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
    assert await inbox.receive("syn_a", entry(1)) is Receipt.APPENDED
    assert await inbox.receive("syn_a", entry(1)) is Receipt.DUPLICATE
    assert await inbox.entries("syn_a") == [entry(1)]
    assert await inbox.learners() == ["syn_a"]
    assert 0 < await redis_client.ttl(f"{REDIS_PREFIX}seen:1") <= 24 * 3600


async def test_inbox_is_ordered_and_ack_is_idempotent(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 10)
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


async def test_redelivered_update_is_not_counted_against_the_rate_limit(
    redis_client: aioredis.Redis,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 3)
    for update_id in (1, 1, 1, 2, 2, 3):
        await inbox.receive("syn_a", entry(update_id))
    assert await inbox.receive("syn_a", entry(4)) is Receipt.RATE_LIMITED
    assert [e.update_id for e in await inbox.entries("syn_a")] == [1, 2, 3]
    assert await redis_client.get(f"{REDIS_PREFIX}rate:syn_a") == "4"


async def test_refused_update_stays_seen_and_redelivery_does_not_count_again(
    redis_client: aioredis.Redis,
) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 1)
    await inbox.receive("syn_a", entry(1))
    assert await inbox.receive("syn_a", entry(2)) is Receipt.RATE_LIMITED
    assert await inbox.receive("syn_a", entry(2)) is Receipt.DUPLICATE
    assert await redis_client.get(f"{REDIS_PREFIX}rate:syn_a") == "2"
    assert [e.update_id for e in await inbox.entries("syn_a")] == [1]


async def test_rate_limit_keys_carry_the_prefix_and_expire(redis_client: aioredis.Redis) -> None:
    inbox = Inbox(redis_client, REDIS_PREFIX, 2)
    receipts = [await inbox.receive("syn_x", entry(n)) for n in (1, 2, 3)]
    assert receipts == [Receipt.APPENDED, Receipt.APPENDED, Receipt.RATE_LIMITED]
    keys = [key async for key in redis_client.scan_iter(f"{REDIS_PREFIX}rate:*")]
    assert keys == [f"{REDIS_PREFIX}rate:syn_x"]
    assert 0 < await redis_client.ttl(keys[0]) <= 60
