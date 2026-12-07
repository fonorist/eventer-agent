"""Settings from the environment (config.load_settings)."""

import pytest

from eventer_agent.config import ConfigError, Settings, load_settings

TOKEN = "123456:secret-token-value"


def test_reads_token_and_defaults() -> None:
    # Act
    settings = load_settings({"TELEGRAM_BOT_TOKEN": TOKEN})

    # Assert
    assert settings == Settings(telegram_bot_token=TOKEN, log_level="INFO")


def test_log_level_is_case_insensitive() -> None:
    # Act
    settings = load_settings({"TELEGRAM_BOT_TOKEN": TOKEN, "LOG_LEVEL": "debug"})

    # Assert
    assert settings.log_level == "DEBUG"


@pytest.mark.parametrize("env", [{}, {"TELEGRAM_BOT_TOKEN": "   "}], ids=["missing", "blank"])
def test_missing_token_says_how_to_fix(env: dict[str, str]) -> None:
    # Act + Assert
    with pytest.raises(ConfigError, match="TELEGRAM_BOT_TOKEN is not set.*BotFather"):
        load_settings(env)


def test_unknown_log_level_is_refused() -> None:
    # Act + Assert
    with pytest.raises(ConfigError, match="LOG_LEVEL must be one of"):
        load_settings({"TELEGRAM_BOT_TOKEN": TOKEN, "LOG_LEVEL": "LOUD"})


def test_token_never_shows_in_repr() -> None:
    """Printing or logging the settings must not leak the token."""
    # Act
    text = repr(load_settings({"TELEGRAM_BOT_TOKEN": TOKEN}))

    # Assert
    assert TOKEN not in text
