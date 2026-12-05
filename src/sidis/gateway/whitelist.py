from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.gateway.consent import has_active_consent
from sidis.gateway.testers import tester_may_be_served


class Refusal(StrEnum):
    UNLISTED_TESTER = "unlisted_tester"
    NO_CONSENT = "no_consent"
    RATE_LIMITED = "rate_limited"


class Whitelist:
    """Decides whether a resolved, unrevoked learner may be served. Refusals get no reply.

    A tester must be listed in ADMIN_TELEGRAM_IDS, then every learner needs active consent.
    The rate limit is counted by `Inbox.receive`, together with dedup, so it cannot double count.
    """

    def __init__(
        self, sessions: async_sessionmaker, admin_telegram_ids: frozenset[int] = frozenset()
    ) -> None:
        self._sessions = sessions
        self._admin_telegram_ids = admin_telegram_ids

    async def check(self, learner_key: str, telegram_user_id: int) -> Refusal | None:
        if not tester_may_be_served(learner_key, telegram_user_id, self._admin_telegram_ids):
            return Refusal.UNLISTED_TESTER
        if not await has_active_consent(self._sessions, learner_key, datetime.now(UTC)):
            return Refusal.NO_CONSENT
        return None
