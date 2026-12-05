import os
from collections.abc import Mapping
from functools import lru_cache

from dotenv import dotenv_values
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from sidis.crashpoints import LIVE_RUN_ENV_VAR, TEST_ONLY_SETTINGS
from sidis.db.session import Role, role_url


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

    def url_for(self, role: Role) -> str:
        explicit = getattr(self, f"{role.name.lower()}_database_url", None)
        return role_url(self.database_url, role, explicit)


class Settings(DatabaseSettings):
    telegram_bot_token: SecretStr
    telegram_api_base: str = "https://api.telegram.org"
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_prefix: str = "sidis:"
    log_pepper: SecretStr
    max_concurrent_learners: int = 8
    recursion_limit: int = 25
    reply_max_chars: int = 4000
    polling_timeout: int = 10

    test_gateway_handle_as_tasks: bool = False
    test_gateway_handler_delay: float = 0.0
    test_load_state_write: bool = False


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
