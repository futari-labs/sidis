import pytest
from pydantic import ValidationError

from sidis.config import Settings


def settings(monkeypatch: pytest.MonkeyPatch, value: str | None) -> Settings:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("LOG_PEPPER", "pepper")
    if value is None:
        monkeypatch.delenv("ADMIN_TELEGRAM_IDS", raising=False)
    else:
        monkeypatch.setenv("ADMIN_TELEGRAM_IDS", value)
    return Settings(_env_file=None)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, frozenset()),
        ("", frozenset()),
        ("10000000000001", frozenset({10000000000001})),
        (
            " 10000000000001 , 10000000000002,,10000000000001",
            frozenset({10000000000001, 10000000000002}),
        ),
    ],
)
def test_admin_ids_parse_into_a_frozenset(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: frozenset[int]
) -> None:
    assert settings(monkeypatch, value).admin_telegram_ids == expected


@pytest.mark.parametrize("value", ["10000000000001,abc", "[10000000000001]", "-5", "0"])
def test_malformed_admin_ids_fail_without_echoing_the_input(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        settings(monkeypatch, value)
    assert "10000000000001" not in str(caught.value)


def test_settings_repr_and_dump_hold_no_admin_id(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = settings(monkeypatch, "10000000000001")
    assert loaded.admin_telegram_ids == frozenset({10000000000001})
    for text in (repr(loaded), str(loaded), loaded.model_dump_json()):
        assert "10000000000001" not in text
        assert "100000" not in text
