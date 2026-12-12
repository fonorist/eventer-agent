"""Settings from the environment (config.load_settings)."""

import pytest

from eventer_agent.config import (
    DEFAULT_MCP_URL,
    DEFAULT_MODEL,
    ConfigError,
    Settings,
    load_settings,
)

TOKEN = "123456:secret-token-value"
API_KEY = "sk-ant-secret-key"
EVENTER_TOKEN = "etk_secret_eventer_token"
REQUIRED = {
    "TELEGRAM_BOT_TOKEN": TOKEN,
    "ANTHROPIC_API_KEY": API_KEY,
    "EVENTER_TOKEN": EVENTER_TOKEN,
}


def test_reads_required_values_and_defaults() -> None:
    # Act
    settings = load_settings(REQUIRED)

    # Assert
    assert settings == Settings(
        telegram_bot_token=TOKEN,
        anthropic_api_key=API_KEY,
        eventer_token=EVENTER_TOKEN,
        owner_telegram_id=None,
        eventer_mcp_url=DEFAULT_MCP_URL,
        model=DEFAULT_MODEL,
        log_level="INFO",
    )


def test_reads_optional_values() -> None:
    # Arrange
    env = {
        **REQUIRED,
        "OWNER_TELEGRAM_ID": " 123456789 ",
        "EVENTER_MCP_URL": "https://eventer.example.com/mcp",
        "MODEL": "claude-haiku-5-5",
        "LOG_LEVEL": "debug",
    }

    # Act
    settings = load_settings(env)

    # Assert
    assert (
        settings.owner_telegram_id,
        settings.eventer_mcp_url,
        settings.model,
        settings.log_level,
    ) == (123456789, "https://eventer.example.com/mcp", "claude-haiku-5-5", "DEBUG")


@pytest.mark.parametrize(
    ("missing", "hint"),
    [
        ("TELEGRAM_BOT_TOKEN", "BotFather"),
        ("ANTHROPIC_API_KEY", "console.anthropic.com"),
        ("EVENTER_TOKEN", "eventer-mcp user create"),
    ],
)
def test_a_missing_required_value_says_how_to_fix(missing: str, hint: str) -> None:
    # Arrange
    env = {**REQUIRED, missing: "   "}

    # Act + Assert
    with pytest.raises(ConfigError, match=f"{missing} is not set.*{hint}"):
        load_settings(env)


@pytest.mark.parametrize("value", ["@george", "²", "-5", "1.5"])
def test_owner_id_must_be_a_plain_number(value: str) -> None:
    # Act + Assert - "²" passes isdigit() but int() can't read it
    with pytest.raises(ConfigError, match="OWNER_TELEGRAM_ID must be your numeric"):
        load_settings({**REQUIRED, "OWNER_TELEGRAM_ID": value})


def test_unknown_log_level_is_refused() -> None:
    # Act + Assert
    with pytest.raises(ConfigError, match="LOG_LEVEL must be one of"):
        load_settings({**REQUIRED, "LOG_LEVEL": "LOUD"})


def test_secrets_never_show_in_repr() -> None:
    """Printing or logging the settings must not leak any secret."""
    # Act
    text = repr(load_settings(REQUIRED))

    # Assert
    assert [secret for secret in (TOKEN, API_KEY, EVENTER_TOKEN) if secret in text] == []
