"""Langfuse traces and Sentry errors. Both carry `learner_key` only.

A Telegram ID, a chat ID, and the HMAC of either never reach a trace or an error event.
Both services stay off until their keys are set, because the institutional storage question
in docs/brief.md is open.
"""

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import sentry_sdk
from langchain_core.callbacks import BaseCallbackHandler
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sentry_sdk.integrations.anthropic import AnthropicIntegration
from sentry_sdk.integrations.logging import LoggingIntegration

REDACTED = "[redacted]"
_DENIED_KEY = re.compile(r"telegram|chat_id|from_id|user_id|pepper|secret|bot_token", re.I)
_HMAC_HEX = re.compile(r"\b[0-9a-fA-F]{64}\b")
_LONG_NUMBER = re.compile(r"\d{6,}")


class ObservabilitySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    sentry_dsn: SecretStr = SecretStr("")
    langfuse_public_key: SecretStr = SecretStr("")
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_host: str = ""


def scrub(value: Any, *, numbers: bool = False) -> Any:
    """Redact denied keys and 64-hex strings. `numbers` also redacts runs of 6+ digits."""
    if isinstance(value, dict):
        return {
            key: REDACTED
            if isinstance(key, str) and _DENIED_KEY.search(key)
            else scrub(item, numbers=numbers)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [scrub(item, numbers=numbers) for item in value]
    if isinstance(value, str):
        value = _HMAC_HEX.sub(REDACTED, value)
        return _LONG_NUMBER.sub(REDACTED, value) if numbers else value
    return value


def _langfuse_mask(*, data: Any, **_: Any) -> Any:
    return scrub(data)


def scrub_sentry_event(event: Any, hint: Any) -> Any:
    event = scrub(event)
    event.pop("user", None)
    event.pop("request", None)
    for key in ("message", "logentry"):
        if key in event:
            event[key] = scrub(event[key], numbers=True)
    for exception in event.get("exception", {}).get("values", []):
        exception["value"] = scrub(exception.get("value"), numbers=True)
    return event


class TurnTraceHandler(CallbackHandler):
    """Traces node names, timing and status, not each node's graph state.

    The state holds student text and replies, and serializing it costs CPU on the bot's one core.
    A node error becomes a span status message, which `mask` does not cover, so it is scrubbed
    here: aiogram renders the chat ID into its flood-control error text.
    """

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: Any,
        *,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        if parent_run_id is not None:
            tags, metadata = None, None
        return super().on_chain_start(
            serialized, None, parent_run_id=parent_run_id, tags=tags, metadata=metadata, **kwargs
        )

    def on_chain_end(self, outputs: Any, **kwargs: Any) -> Any:
        kwargs.pop("inputs", None)
        return super().on_chain_end(None, **kwargs)

    def _get_error_level_and_status_message(
        self, error: BaseException
    ) -> tuple[Literal["DEFAULT", "ERROR"], str]:
        level, message = super()._get_error_level_and_status_message(error)
        return level, scrub(message, numbers=True)


@dataclass(frozen=True)
class Observability:
    langfuse: Langfuse | None = None
    langfuse_public_key: str = ""
    sentry_enabled: bool = False

    def callbacks(self) -> list[BaseCallbackHandler]:
        return [TurnTraceHandler(public_key=self.langfuse_public_key)] if self.langfuse else []

    def flush(self) -> None:
        if self.langfuse:
            self.langfuse.flush()
        if self.sentry_enabled:
            sentry_sdk.flush()


def init_observability(settings: ObservabilitySettings) -> Observability:
    dsn = settings.sentry_dsn.get_secret_value()
    if dsn:
        sentry_sdk.init(
            dsn=dsn,
            max_breadcrumbs=0,
            before_send=scrub_sentry_event,
            integrations=[LoggingIntegration(level=None, event_level=logging.ERROR)],
            disabled_integrations=[AnthropicIntegration()],
            data_collection={
                "user_info": False,
                "http_bodies": [],
                "stack_frame_variables": False,
                "database_query_data": False,
                "queues": False,
            },
        )
    public_key = settings.langfuse_public_key.get_secret_value()
    secret_key = settings.langfuse_secret_key.get_secret_value()
    langfuse = None
    if public_key and secret_key:
        langfuse = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            base_url=settings.langfuse_host or None,
            mask=_langfuse_mask,
        )
    return Observability(langfuse, public_key, bool(dsn))


def turn_metadata(learner_key: str, update_id: int) -> dict[str, Any]:
    return {
        "langfuse_user_id": learner_key,
        "langfuse_session_id": learner_key,
        "update_id": update_id,
    }


@contextmanager
def learner_scope(learner_key: str) -> Iterator[None]:
    """Tag Sentry events raised inside with the learner, and report the escaping exception."""
    with sentry_sdk.isolation_scope() as scope:
        scope.set_tag("learner_key", learner_key)
        try:
            yield
        except Exception:
            sentry_sdk.capture_exception()
            raise
