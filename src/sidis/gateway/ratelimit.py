import redis.asyncio as aioredis

WINDOW_SECONDS = 60

# The window opens at a learner's first counted message and the key expires with it, so no
# burst can exceed the limit inside one window, whatever the clock minute is.
COUNT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


class RateLimiter:
    def __init__(self, client: aioredis.Redis, prefix: str, limit: int) -> None:
        self._prefix = prefix
        self._limit = limit
        self._count = client.register_script(COUNT_SCRIPT)

    async def allow(self, learner_key: str) -> bool:
        count = await self._count(keys=[f"{self._prefix}rate:{learner_key}"], args=[WINDOW_SECONDS])
        return int(count) <= self._limit
