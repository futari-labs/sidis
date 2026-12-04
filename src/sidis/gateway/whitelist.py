from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.gateway.consent import has_active_consent


class Refusal(StrEnum):
    NO_CONSENT = "no_consent"
    RATE_LIMITED = "rate_limited"


class Whitelist:
    """Decides whether a resolved, unrevoked learner has consent. Refusals get no reply.

    The rate limit is counted by `Inbox.receive`, together with dedup, so it cannot double count.
    """

    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def check(self, learner_key: str) -> Refusal | None:
        if not await has_active_consent(self._sessions, learner_key, datetime.now(UTC)):
            return Refusal.NO_CONSENT
        return None
