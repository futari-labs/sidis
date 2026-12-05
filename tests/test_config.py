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


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TURN_RETRY_BACKOFF_SECONDS", "[]"),
        ("TURN_RETRY_BACKOFF_SECONDS", "[1.0, -1.0]"),
        ("WORKER_ERROR_BACKOFF_SECONDS", "0"),
        ("WORKER_ERROR_BACKOFF_SECONDS", "-1"),
    ],
)
def test_retry_settings_reject_unusable_values(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_retry_settings_accept_zero_delays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    monkeypatch.setenv("TURN_RETRY_BACKOFF_SECONDS", "[0, 0]")
    assert Settings(_env_file=None).turn_retry_backoff_seconds == [0, 0]


def test_settings_error_hides_secret_input(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "987654:ZZZ-known-secret-token"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", secret)
    monkeypatch.delenv("LOG_PEPPER", raising=False)
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None)
    text = str(caught.value)
    assert "log_pepper" in text
    for start in range(len(secret) - 5):
        assert secret[start : start + 6] not in text


@pytest.mark.parametrize("value", ["0", "-1"])
def test_rate_limit_must_be_a_positive_integer(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
