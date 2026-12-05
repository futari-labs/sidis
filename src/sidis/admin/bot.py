import asyncio
import logging
import time
from datetime import timedelta

from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import Message
from aiogram.utils.token import TokenValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from sidis.admin.views import escalations_text, status_text
from sidis.config import Settings
from sidis.db.engine import make_sessions
from sidis.db.session import Role, admin_engine, verify_role
from sidis.gateway.identity import log_id

log = logging.getLogger(__name__)

IDENTITY_RETRY_START = 1.0
IDENTITY_RETRY_MAX = 60.0
STOP_TIMEOUT = 5.0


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
        router = Router()
        router.message.register(self.on_message)
        self.dispatcher = Dispatcher()
        self.dispatcher.include_router(router)
        self.task: asyncio.Task[None] | None = None
        self.stopping: asyncio.Task[None] | None = None

    async def on_message(self, message: Message) -> None:
        sender = message.from_user
        private = (
            sender is not None and message.chat.type == "private" and message.chat.id == sender.id
        )
        if sender is None or not private or sender.id not in self.admin_telegram_ids:
            who = "none" if sender is None else log_id(self.pepper, sender.id)
            log.info("admin bot ignored sender=%s chat=%s", who, message.chat.type)
            return
        command = (message.text or "").split(maxsplit=1)[:1]
        name = command[0].split("@")[0] if command else ""
        if name == "/status":
            uptime = timedelta(seconds=time.monotonic() - self.started)
            await message.answer(await status_text(self.sessions, uptime))
        elif name == "/escalations":
            await message.answer(await escalations_text(self.sessions))

    def start(self, polling_timeout: int) -> None:
        self.task = asyncio.create_task(self.run(polling_timeout))

    async def begin_shutdown(self) -> None:
        """Start the shutdown once. The student bot calls it as it stops, so both close at once."""
        if self.stopping is None:
            self.stopping = asyncio.create_task(self.stop_and_close())

    async def shutdown(self) -> None:
        await self.begin_shutdown()
        assert self.stopping is not None
        await self.stopping

    async def stop_and_close(self) -> None:
        """Stop polling, then release the session and engine. Never raises."""
        try:
            task = self.task
            if task is not None:
                try:
                    await self.dispatcher.stop_polling()
                except RuntimeError:
                    task.cancel()
                done, _ = await asyncio.wait({task}, timeout=STOP_TIMEOUT)
                if not done:
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await self.close()
        except Exception as error:
            log.error("admin bot shutdown failed: %s", type(error).__name__)

    async def close(self) -> None:
        await self.bot.session.close()
        if self.engine is not None:
            await self.engine.dispose()

    async def wait_for_identity(self) -> None:
        """getMe can fail while Telegram is unreachable. Retry with backoff, log the type only."""
        delay = IDENTITY_RETRY_START
        while True:
            try:
                await self.bot.me()
                return
            except Exception as error:
                log.warning(
                    "admin bot getMe failed: %s; retry in %.0fs", type(error).__name__, delay
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, IDENTITY_RETRY_MAX)

    async def run(self, polling_timeout: int) -> None:
        """Poll until stopped. A failure is logged and never reaches the student bot."""
        try:
            await self.wait_for_identity()
            await self.dispatcher.start_polling(
                self.bot,
                handle_signals=False,
                polling_timeout=polling_timeout,
                allowed_updates=["message"],
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.error("admin bot stopped: %s", type(error).__name__)


async def make_admin_bot(settings: Settings) -> AdminBot | None:
    """None when the admin token is unset or no admin ID is configured.

    Reads run as `sidis_admin`, which holds only the columns the two views select.
    Raises WrongRoleError when the connection is not that role.
    """
    token = settings.admin_telegram_bot_token
    if token is None or not token.get_secret_value():
        return None
    if not settings.admin_telegram_ids:
        log.warning("admin bot not started: ADMIN_TELEGRAM_IDS is empty")
        return None
    if token.get_secret_value() == settings.telegram_bot_token.get_secret_value():
        log.error("admin bot not started: ADMIN_TELEGRAM_BOT_TOKEN equals TELEGRAM_BOT_TOKEN")
        return None
    try:
        bot = Bot(
            token.get_secret_value(),
            session=AiohttpSession(api=TelegramAPIServer.from_base(settings.telegram_api_base)),
        )
    except TokenValidationError as error:
        log.warning("admin bot not started: %s", type(error).__name__)
        return None
    engine = admin_engine(settings.url_for(Role.ADMIN))
    try:
        await verify_role(engine, Role.ADMIN)
    except BaseException:
        await engine.dispose()
        await bot.session.close()
        raise
    return AdminBot(
        bot,
        make_sessions(engine),
        settings.admin_telegram_ids,
        settings.log_pepper.get_secret_value(),
        engine,
    )
