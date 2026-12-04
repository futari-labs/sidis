from functools import lru_cache

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    telegram_bot_token: SecretStr
    telegram_api_base: str = "https://api.telegram.org"
    database_url: str = "postgresql+psycopg:///sidis"
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_prefix: str = "sidis:"
    log_pepper: SecretStr
    max_concurrent_learners: int = 8
    recursion_limit: int = 25
    reply_max_chars: int = 4000
    polling_timeout: int = 10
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


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg:///sidis"
