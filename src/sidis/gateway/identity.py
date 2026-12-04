import hashlib
import hmac

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.db.models import IdentityMap


def log_id(pepper: str, telegram_user_id: int) -> str:
    return hmac.new(pepper.encode(), str(telegram_user_id).encode(), hashlib.sha256).hexdigest()


async def active_learner_key(sessions: async_sessionmaker, telegram_user_id: int) -> str | None:
    async with sessions() as session:
        return await session.scalar(
            select(IdentityMap.learner_key).where(
                IdentityMap.telegram_user_id == telegram_user_id,
                IdentityMap.revoked_at.is_(None),
            )
        )


async def active_chat_id(sessions: async_sessionmaker, learner_key: str) -> int | None:
    async with sessions() as session:
        return await session.scalar(
            select(IdentityMap.telegram_user_id).where(
                IdentityMap.learner_key == learner_key,
                IdentityMap.revoked_at.is_(None),
            )
        )
