import os
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from dotenv import dotenv_values
from pydantic import BeforeValidator, Field, PositiveInt, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from sidis.crashpoints import LIVE_RUN_ENV_VAR, TEST_ONLY_SETTINGS
from sidis.db.session import Role, role_url


def parse_telegram_ids(value: object) -> object:
    """Parse a comma-separated list of Telegram IDs. Error text never echoes the input."""
    if not isinstance(value, str):
        return value
    parts = [part.strip() for part in value.split(",")]
    try:
        ids = frozenset(int(part) for part in parts if part)
    except ValueError:
        raise ValueError("must be comma-separated integers") from None
    if any(i <= 0 for i in ids):
        raise ValueError("Telegram IDs must be positive integers")
    return ids


TelegramIds = Annotated[frozenset[int], NoDecode, BeforeValidator(parse_telegram_ids)]


class DatabaseSettings(BaseSettings):
    """`database_url` is the owner connection: migrations, seeding and the base for role URLs."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    database_url: str = Field(default="postgresql+psycopg:///sidis", repr=False)
    tutor_database_url: str | None = Field(default=None, repr=False)
    commit_database_url: str | None = Field(default=None, repr=False)
    gateway_database_url: str | None = Field(default=None, repr=False)
    checkpoint_database_url: str | None = Field(default=None, repr=False)
    enrol_database_url: str | None = Field(default=None, repr=False)
    admin_database_url: str | None = Field(default=None, repr=False)

    def url_for(self, role: Role) -> str:
        explicit = getattr(self, f"{role.name.lower()}_database_url", None)
        return role_url(self.database_url, role, explicit)


class AnthropicSettings(BaseSettings):
    """The Anthropic key comes from `.env` only. Errors never echo the input."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    anthropic_api_key: SecretStr | None = None
    anthropic_teacher_model: str = "claude-sonnet-5-5"
    anthropic_guard_model: str = "claude-haiku-5-5"
    anthropic_max_output_tokens: PositiveInt = 2048
    anthropic_timeout_seconds: float = Field(default=60.0, gt=0)
    anthropic_price_table: Path | None = None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, dotenv_settings)


class Settings(DatabaseSettings):
    telegram_bot_token: SecretStr
    telegram_api_base: str = "https://api.telegram.org"
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_prefix: str = "sidis:"
    log_pepper: SecretStr
    admin_telegram_bot_token: SecretStr | None = None
    max_concurrent_learners: int = 8
    recursion_limit: int = 25
    reply_max_chars: int = 4000
    input_max_chars: int = 4000
    polling_timeout: int = 10
    rate_limit_per_minute: PositiveInt = 10
    admin_telegram_ids: TelegramIds = Field(default=frozenset(), repr=False, exclude=True)
    checkpoint_prune_interval_seconds: int = Field(default=900, gt=0)
    checkpoint_prune_min_age_seconds: int = Field(default=3600, ge=0)
    turn_retry_backoff_seconds: list[float] = [1.0, 2.0, 4.0]
    worker_error_backoff_seconds: float = 1.0

    @field_validator("turn_retry_backoff_seconds")
    @classmethod
    def _backoff_has_retries(cls, value: list[float]) -> list[float]:
        if not value or any(delay < 0 for delay in value):
            raise ValueError("turn_retry_backoff_seconds needs at least one non-negative delay")
        return value

    @field_validator("worker_error_backoff_seconds")
    @classmethod
    def _error_backoff_positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("worker_error_backoff_seconds must be greater than 0")
        return value

    test_gateway_handle_as_tasks: bool = False
    test_gateway_handler_delay: float = 0.0
    test_load_state_write: bool = False
    test_hold_delivery_for: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


def guard_test_only_settings(
    environ: Mapping[str, str] | None = None, env_file: str = ".env"
) -> None:
    """Exit naming the setting when a test-only setting is set outside a live run."""
    environ = os.environ if environ is None else environ
    if environ.get(LIVE_RUN_ENV_VAR) == "1":
        return
    present = {k.upper() for k, v in environ.items() if v}
    present |= {k.upper() for k, v in dotenv_values(env_file).items() if v}
    for name in TEST_ONLY_SETTINGS:
        if name in present:
            raise SystemExit(
                f"refusing to start: test-only setting {name} is set outside a live run"
            )
