import asyncio
import logging
import time
from datetime import timedelta

from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from sidis.admin.views import (
    escalations_text,
    make_readonly_engine,
    make_readonly_sessions,
    status_text,
)
from sidis.config import Settings
from sidis.gateway.identity import log_id

log = logging.getLogger(__name__)


class AdminBot:
    """Read-only operator bot. It answers only the IDs in ADMIN_TELEGRAM_IDS."""

    def __init__(
        self,
        bot: Bot,
        sessions: async_sessionmaker,
        admin_telegram_ids: frozenset[int],
        pepper: str,
        engine: AsyncEngine | None = None,
    ) -> None:
        self.bot = bot
        self.sessions = sessions
        self.admin_telegram_ids = admin_telegram_ids
        self.pepper = pepper
        self.engine = engine
        self.started = time.monotonic()

    def router(self) -> Router:
        router = Router()
        router.message.register(self.on_message)
        return router

    async def on_message(self, message: Message) -> None:
        sender = message.from_user
        if sender is None or sender.id not in self.admin_telegram_ids:
            who = "none" if sender is None else log_id(self.pepper, sender.id)
            log.info("admin bot ignored sender=%s", who)
            return
        command = (message.text or "").split(maxsplit=1)[:1]
        name = command[0].split("@")[0] if command else ""
        if name == "/status":
            uptime = timedelta(seconds=time.monotonic() - self.started)
            await message.answer(await status_text(self.sessions, uptime))
        elif name == "/escalations":
            await message.answer(await escalations_text(self.sessions))

    async def close(self) -> None:
        await self.bot.session.close()
        if self.engine is not None:
            await self.engine.dispose()

    async def run(self, polling_timeout: int) -> None:
        """Poll until cancelled. A failure is logged and never reaches the student bot."""
        dispatcher = Dispatcher()
        dispatcher.include_router(self.router())
        try:
            await dispatcher.start_polling(
                self.bot,
                handle_signals=False,
                polling_timeout=polling_timeout,
                allowed_updates=["message"],
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.error("admin bot stopped: %s", type(error).__name__)


def make_admin_bot(settings: Settings) -> AdminBot | None:
    """None when the admin token is unset or no admin ID is configured."""
    token = settings.admin_telegram_bot_token
    if token is None or not token.get_secret_value():
        return None
    if not settings.admin_telegram_ids:
        log.warning("admin bot not started: ADMIN_TELEGRAM_IDS is empty")
        return None
    bot = Bot(
        token.get_secret_value(),
        session=AiohttpSession(api=TelegramAPIServer.from_base(settings.telegram_api_base)),
    )
    engine = make_readonly_engine(settings.database_url)
    return AdminBot(
        bot,
        make_readonly_sessions(engine),
        settings.admin_telegram_ids,
        settings.log_pepper.get_secret_value(),
        engine,
    )
