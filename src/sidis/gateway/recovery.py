import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from aiogram import Bot
from aiogram.enums import ChatAction
from langgraph.types import StateSnapshot
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.gateway.identity import active_chat_id
from sidis.gateway.inbox import InboxEntry

log = logging.getLogger(__name__)

TYPING_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class Resume:
    pass


@dataclass(frozen=True)
class Start:
    pass


@dataclass(frozen=True)
class Complete:
    pass


Decision = Resume | Start | Complete


@dataclass(frozen=True)
class ThreadView:
    """`tasks` names every task of the latest checkpoint's step, finished or not.

    LangGraph's `next` leaves out a task whose writes are saved, so a crash just after
    `__start__` ran shows an empty `next` before any node ran. Only a finished run has no tasks.
    `finished` names the tasks whose writes are saved: LangGraph gives only those a `result`.
    """

    update_id: int | None
    tasks: tuple[str, ...]
    finished: frozenset[str] = frozenset()

    @classmethod
    def from_snapshot(cls, snapshot: StateSnapshot) -> "ThreadView":
        return cls(
            update_id=snapshot.values.get("update_id"),
            tasks=tuple(task.name for task in snapshot.tasks),
            finished=frozenset(task.name for task in snapshot.tasks if task.result is not None),
        )


def recover(head: InboxEntry, state: ThreadView | None) -> Decision:
    if state is None or state.update_id != head.update_id:
        return Start()
    return Resume() if state.tasks else Complete()


def reply_sent(decision: Decision, state: ThreadView | None) -> bool:
    """True when the reply went out and only `commit` is left to run."""
    if not isinstance(decision, Resume) or state is None:
        return False
    return state.tasks == ("commit",) or (state.tasks == ("send",) and "send" in state.finished)


def reply_pending(decision: Decision, state: ThreadView | None) -> bool:
    """True when the turn has not yet sent its reply, so the learner is still waiting."""
    return not isinstance(decision, Complete) and not reply_sent(decision, state)


def make_typing(bot: Bot, sessions: async_sessionmaker) -> Callable[[str], Awaitable[None]]:
    async def typing(learner_key: str) -> None:
        try:
            chat_id = await active_chat_id(sessions, learner_key)
            if chat_id is not None:
                await asyncio.wait_for(
                    bot.send_chat_action(chat_id, ChatAction.TYPING), TYPING_TIMEOUT_SECONDS
                )
        except Exception as error:
            log.warning("recovery typing indicator failed error=%s", type(error).__name__)

    return typing
