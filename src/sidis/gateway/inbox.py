import json
from dataclasses import asdict, dataclass
from enum import StrEnum

import redis.asyncio as aioredis

SEEN_TTL_SECONDS = 24 * 3600
RATE_WINDOW_SECONDS = 60

# One atomic step marks the update seen, counts it against the learner's rate window, and appends
# it. The count runs only when `seen` is newly set, so a redelivered update never counts twice,
# and a crash cannot separate the count from the receipt. The window opens at the learner's first
# counted update and the key expires with it. A refused update stays seen and is not appended.
RECEIVE_SCRIPT = """
if not redis.call('SET', KEYS[1], '1', 'NX', 'EX', ARGV[1]) then
  return 0
end
local count = redis.call('INCR', KEYS[4])
if count == 1 then
  redis.call('EXPIRE', KEYS[4], ARGV[5])
end
if count > tonumber(ARGV[4]) then
  return 2
end
redis.call('RPUSH', KEYS[2], ARGV[2])
redis.call('SADD', KEYS[3], ARGV[3])
return 1
"""

ACK_SCRIPT = """
for _, raw in ipairs(redis.call('LRANGE', KEYS[1], 0, -1)) do
  if cjson.decode(raw).update_id == tonumber(ARGV[2]) then
    redis.call('LREM', KEYS[1], 1, raw)
  end
end
if redis.call('LLEN', KEYS[1]) == 0 then
  redis.call('SREM', KEYS[2], ARGV[1])
end
return 1
"""


class Receipt(StrEnum):
    APPENDED = "appended"
    DUPLICATE = "duplicate"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class InboxEntry:
    update_id: int
    text: str
    received_at: str


class Inbox:
    def __init__(self, client: aioredis.Redis, prefix: str, rate_limit_per_minute: int) -> None:
        self._client = client
        self._prefix = prefix
        self._rate_limit = rate_limit_per_minute
        self._receive = client.register_script(RECEIVE_SCRIPT)
        self._ack = client.register_script(ACK_SCRIPT)

    def _seen_key(self, update_id: int) -> str:
        return f"{self._prefix}seen:{update_id}"

    def _inbox_key(self, learner_key: str) -> str:
        return f"{self._prefix}inbox:{learner_key}"

    @property
    def _learners_key(self) -> str:
        return f"{self._prefix}inbox:learners"

    async def receive(self, learner_key: str, entry: InboxEntry) -> Receipt:
        outcome = await self._receive(
            keys=[
                self._seen_key(entry.update_id),
                self._inbox_key(learner_key),
                self._learners_key,
                f"{self._prefix}rate:{learner_key}",
            ],
            args=[
                SEEN_TTL_SECONDS,
                json.dumps(asdict(entry)),
                learner_key,
                self._rate_limit,
                RATE_WINDOW_SECONDS,
            ],
        )
        return (Receipt.DUPLICATE, Receipt.APPENDED, Receipt.RATE_LIMITED)[int(outcome)]

    async def head(self, learner_key: str) -> InboxEntry | None:
        raw = await self._client.lindex(self._inbox_key(learner_key), 0)
        return InboxEntry(**json.loads(raw)) if raw else None

    async def entries(self, learner_key: str) -> list[InboxEntry]:
        raws = await self._client.lrange(self._inbox_key(learner_key), 0, -1)
        return [InboxEntry(**json.loads(raw)) for raw in raws]

    async def ack(self, learner_key: str, update_id: int) -> None:
        await self._ack(
            keys=[self._inbox_key(learner_key), self._learners_key],
            args=[learner_key, update_id],
        )

    async def learners(self) -> list[str]:
        return sorted(await self._client.smembers(self._learners_key))
