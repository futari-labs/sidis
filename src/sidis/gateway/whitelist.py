from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.gateway.consent import has_active_consent
from sidis.gateway.ratelimit import RateLimiter


class Refusal(StrEnum):
    NO_CONSENT = "no_consent"
    RATE_LIMITED = "rate_limited"


class Whitelist:
    """Decides whether a resolved, unrevoked learner may be served. Refusals get no reply."""

    def __init__(self, sessions: async_sessionmaker, limiter: RateLimiter) -> None:
        self._sessions = sessions
        self._limiter = limiter

    async def check(self, learner_key: str) -> Refusal | None:
        if not await has_active_consent(self._sessions, learner_key, datetime.now(UTC)):
            return Refusal.NO_CONSENT
        if not await self._limiter.allow(learner_key):
            return Refusal.RATE_LIMITED
        return None
