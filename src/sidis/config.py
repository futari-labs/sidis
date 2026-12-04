from functools import lru_cache

from pydantic import Field, SecretStr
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
    checkpoint_prune_interval_seconds: int = Field(default=900, gt=0)
    checkpoint_prune_min_age_seconds: int = Field(default=3600, ge=0)

    test_gateway_handle_as_tasks: bool = False
    test_gateway_handler_delay: float = 0.0
    test_hold_delivery_for: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg:///sidis"
