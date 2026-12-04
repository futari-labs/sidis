import pytest
from pydantic import ValidationError

from sidis.config import Settings


def test_settings_read_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    monkeypatch.setenv("MAX_CONCURRENT_LEARNERS", "3")
    settings = Settings(_env_file=None)
    assert settings.telegram_bot_token.get_secret_value() == "123456:TEST"
    assert settings.max_concurrent_learners == 3
    assert settings.redis_prefix == "sidis:"


def test_settings_require_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("LOG_PEPPER", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_secrets_do_not_leak_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    assert "123456:TEST" not in repr(Settings(_env_file=None))
