import logging
import traceback
from types import TracebackType
from typing import Any

import psycopg
from sqlalchemy.exc import SQLAlchemyError

MAX_CHAIN = 10
_original_factory: Any = None


def is_database_error(exc: BaseException) -> bool:
    return isinstance(exc, SQLAlchemyError | psycopg.Error)


def sqlstate(exc: BaseException) -> str | None:
    for candidate in (exc, getattr(exc, "orig", None), exc.__cause__):
        state = getattr(candidate, "sqlstate", None)
        if isinstance(state, str):
            return state
    return None


def describe(exc: BaseException) -> str:
    kind = f"{type(exc).__module__}.{type(exc).__qualname__}"
    if not is_database_error(exc):
        return kind
    return f"{kind} sqlstate={sqlstate(exc) or 'none'}"


def chain_of(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    pending: BaseException | None = exc
    while pending is not None and pending not in chain and len(chain) < MAX_CHAIN:
        chain.append(pending)
        pending = pending.__cause__ or pending.__context__
    return chain


def has_database_error(exc: BaseException) -> bool:
    return any(is_database_error(e) for e in chain_of(exc))


def safe_exc_text(exc: BaseException, tb: TracebackType | None) -> str:
    frames = "".join(traceback.format_tb(tb))
    names = "\n".join(describe(e) for e in reversed(chain_of(exc)))
    return f"Traceback (most recent call last):\n{frames}{names}"


def _safe_arg(arg: Any) -> Any:
    if isinstance(arg, BaseException) and has_database_error(arg):
        return describe(arg)
    return arg


def scrub(record: logging.LogRecord) -> None:
    exc_info = record.exc_info
    if isinstance(exc_info, tuple) and exc_info[1] is not None and has_database_error(exc_info[1]):
        record.exc_text = safe_exc_text(exc_info[1], exc_info[2])
        record.exc_info = None
    if isinstance(record.msg, BaseException):
        record.msg = _safe_arg(record.msg)
    if isinstance(record.args, tuple):
        record.args = tuple(_safe_arg(a) for a in record.args)
    elif isinstance(record.args, dict):
        record.args = {k: _safe_arg(v) for k, v in record.args.items()}


def install() -> None:
    """Scrub database errors from every log record, on any logger and any handler.

    A filter on the root logger would not see records logged on child loggers, and a
    handler filter would miss handlers added later, so this wraps the record factory.
    """
    global _original_factory
    if _original_factory is not None:
        return
    original = logging.getLogRecordFactory()
    _original_factory = original

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = original(*args, **kwargs)
        scrub(record)
        return record

    logging.setLogRecordFactory(factory)


def uninstall() -> None:
    global _original_factory
    if _original_factory is not None:
        logging.setLogRecordFactory(_original_factory)
        _original_factory = None
