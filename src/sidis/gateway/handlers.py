import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from aiogram import Bot, Router
from aiogram.enums import ChatAction
from aiogram.types import Message, Update
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.crashpoints import crashpoint
from sidis.gateway.identity import active_chat_id, active_learner_key, log_id
from sidis.gateway.inbox import Inbox, InboxEntry

log = logging.getLogger(__name__)


class Gateway:
    def __init__(
        self,
        bot: Bot,
        sessions: async_sessionmaker,
        inbox: Inbox,
        notify: Callable[[str], None],
        pepper: str,
        handler_delay: float = 0.0,
    ) -> None:
        self.bot = bot
        self.sessions = sessions
        self.inbox = inbox
        self.notify = notify
        self.pepper = pepper
        self.handler_delay = handler_delay
        self._background: set[asyncio.Task[None]] = set()

    def router(self) -> Router:
        router = Router()
        router.message.register(self.on_message)
        return router

    async def on_message(self, message: Message, event_update: Update) -> None:
        update_id = event_update.update_id
        if self.handler_delay:
            await asyncio.sleep(self.handler_delay)
        crashpoint("before_receipt", update_id)
        if message.from_user is None or message.text is None:
            log.info("ignored update without sender or text update_id=%s", update_id)
            return
        learner_key = await active_learner_key(self.sessions, message.from_user.id)
        if learner_key is None:
            sender = log_id(self.pepper, message.from_user.id)
            log.info("ignored unknown or revoked sender=%s update_id=%s", sender, update_id)
            return
        entry = InboxEntry(update_id, message.text, datetime.now(UTC).isoformat())
        appended = await self.inbox.receive(learner_key, entry)
        crashpoint("after_receipt", update_id)
        if not appended:
            log.info("dropped duplicate update_id=%s learner=%s", update_id, learner_key)
            return
        log.info("received update_id=%s learner=%s", update_id, learner_key)
        self._start_typing(message.chat.id)
        self.notify(learner_key)

    def _start_typing(self, chat_id: int) -> None:
        task = asyncio.create_task(self._typing(chat_id))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _typing(self, chat_id: int) -> None:
        try:
            await self.bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            log.warning("typing indicator failed", exc_info=True)


def make_deliver(bot: Bot, sessions: async_sessionmaker) -> Callable[[str, str], Awaitable[None]]:
    async def deliver(learner_key: str, text: str) -> None:
        chat_id = await active_chat_id(sessions, learner_key)
        if chat_id is None:
            log.warning("no active identity for learner=%s, reply not sent", learner_key)
            return
        await bot.send_message(chat_id, text)

    return deliver
