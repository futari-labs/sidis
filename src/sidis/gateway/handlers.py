import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import NoReturn

from aiogram import Bot, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import Message, Update
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.crashpoints import crashpoint, receipt_fault
from sidis.gateway.identity import active_chat_id, active_learner_key, log_id
from sidis.gateway.inbox import Inbox, InboxEntry, Receipt
from sidis.gateway.testers import tester_may_be_served
from sidis.gateway.whitelist import Refusal, Whitelist

log = logging.getLogger(__name__)

RECEIPT_FAILURE_EXIT = 70


class Gateway:
    def __init__(
        self,
        bot: Bot,
        sessions: async_sessionmaker,
        inbox: Inbox,
        notify: Callable[[str], None],
        pepper: str,
        whitelist: Whitelist,
        handler_delay: float = 0.0,
    ) -> None:
        self.bot = bot
        self.sessions = sessions
        self.inbox = inbox
        self.notify = notify
        self.pepper = pepper
        self.whitelist = whitelist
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
        try:
            received = await self._record(message, update_id)
        except Exception as error:
            self._fail_closed(error, update_id)
        if received is None:
            return
        learner_key, receipt = received
        crashpoint("after_receipt", update_id)
        if receipt is Receipt.RATE_LIMITED:
            log.info(
                "refused %s update_id=%s learner=%s", Refusal.RATE_LIMITED, update_id, learner_key
            )
            return
        if receipt is Receipt.DUPLICATE:
            log.info("dropped duplicate update_id=%s learner=%s", update_id, learner_key)
            return
        log.info("received update_id=%s learner=%s", update_id, learner_key)
        self._start_typing(message.chat.id)
        self.notify(learner_key)

    async def _record(self, message: Message, update_id: int) -> tuple[str, Receipt] | None:
        """Write the update to the inbox. Returns None when it is ignored."""
        receipt_fault(update_id)
        if message.from_user is None or message.text is None:
            log.info("ignored update without sender or text update_id=%s", update_id)
            return None
        learner_key = await active_learner_key(self.sessions, message.from_user.id)
        if learner_key is None:
            sender = log_id(self.pepper, message.from_user.id)
            log.info("ignored unknown or revoked sender=%s update_id=%s", sender, update_id)
            return None
        refusal = await self.whitelist.check(learner_key, message.from_user.id)
        if refusal is not None:
            sender = log_id(self.pepper, message.from_user.id)
            log.info("refused %s sender=%s update_id=%s", refusal, sender, update_id)
            return None
        entry = InboxEntry(update_id, message.text, datetime.now(UTC).isoformat())
        return learner_key, await self.inbox.receive(learner_key, entry)

    def _fail_closed(self, error: Exception, update_id: int) -> NoReturn:
        # aiogram confirms the offset before the handler runs and swallows handler errors.
        # Exiting is the only way to leave the update unconfirmed so Telegram redelivers it.
        # Log the type only: exception text can carry parameters.
        log.critical(
            "receipt failed, exiting so the update is redelivered update_id=%s error=%s",
            update_id,
            type(error).__name__,
        )
        os._exit(RECEIPT_FAILURE_EXIT)

    def _start_typing(self, chat_id: int) -> None:
        task = asyncio.create_task(self._typing(chat_id))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _typing(self, chat_id: int) -> None:
        try:
            await self.bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            log.warning("typing indicator failed", exc_info=True)


def make_deliver(
    bot: Bot, sessions: async_sessionmaker, admin_telegram_ids: frozenset[int] = frozenset()
) -> Callable[[str, str], Awaitable[bool]]:
    """Returns whether Telegram accepted the reply.

    Only a definitive refusal returns False: no active chat ID, an unlisted tester, or a 403
    from Telegram. Every other error raises.
    """

    async def deliver(learner_key: str, text: str) -> bool:
        chat_id = await active_chat_id(sessions, learner_key)
        if chat_id is None:
            log.warning("no active identity for learner=%s, reply not sent", learner_key)
            return False
        if not tester_may_be_served(learner_key, chat_id, admin_telegram_ids):
            log.warning("learner=%s is not served, reply not sent", learner_key)
            return False
        try:
            await bot.send_message(chat_id, text)
        except TelegramForbiddenError:
            log.warning("telegram refused the reply for learner=%s with 403", learner_key)
            return False
        return True

    return deliver
