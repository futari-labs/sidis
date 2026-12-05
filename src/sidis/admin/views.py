from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from sidis.db.engine import make_sessions
from sidis.db.models import ConversationTurn, EscalationItem
from sidis.db.models.enums import EscalationSeverity, EscalationStatus

READ_ONLY_OPTIONS = "-c default_transaction_read_only=on"
TURN_WINDOW = timedelta(hours=24)
MAX_LISTED = 30


@dataclass(frozen=True)
class OpenEscalation:
    learner_key: str
    severity: EscalationSeverity
    age: timedelta


def make_readonly_engine(database_url: str) -> AsyncEngine:
    """Every transaction on this engine is read-only, so a write raises in Postgres."""
    return create_async_engine(
        database_url,
        pool_size=2,
        max_overflow=0,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"options": READ_ONLY_OPTIONS},
    )


def make_readonly_sessions(engine: AsyncEngine) -> async_sessionmaker:
    return make_sessions(engine)


def format_age(age: timedelta) -> str:
    minutes = max(0, int(age.total_seconds() // 60))
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 24 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // (24 * 60)}d"


async def open_escalations(sessions: async_sessionmaker) -> list[OpenEscalation]:
    async with sessions() as session:
        rows = await session.execute(
            select(
                EscalationItem.learner_key,
                EscalationItem.severity,
                func.now() - EscalationItem.created_at,
            )
            .where(EscalationItem.status == EscalationStatus.OPEN)
            .order_by(EscalationItem.severity, EscalationItem.created_at)
        )
        return [OpenEscalation(key, severity, age) for key, severity, age in rows]


async def turns_in_window(sessions: async_sessionmaker) -> int:
    async with sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(ConversationTurn)
            .where(ConversationTurn.created_at > func.now() - TURN_WINDOW)
        )
        return count or 0


async def status_text(sessions: async_sessionmaker, uptime: timedelta) -> str:
    turns = await turns_in_window(sessions)
    open_count = len(await open_escalations(sessions))
    return (
        f"uptime: {format_age(uptime)}\n"
        f"turns in the last 24h: {turns}\n"
        f"open escalations: {open_count}"
    )


async def escalations_text(sessions: async_sessionmaker) -> str:
    items = await open_escalations(sessions)
    if not items:
        return "no open escalations"
    lines = [f"{i.learner_key} {i.severity.value} {format_age(i.age)}" for i in items[:MAX_LISTED]]
    if len(items) > MAX_LISTED:
        lines.append(f"and {len(items) - MAX_LISTED} more")
    return f"open escalations: {len(items)}\n" + "\n".join(lines)
