"""Settings from the environment (config.load_settings)."""

import base64

import pytest
from pytest_check import check

from eventer_agent.config import (
    DEFAULT_DATABASE_FILE,
    DEFAULT_MCP_URL,
    DEFAULT_MODEL,
    ConfigError,
    Settings,
    load_settings,
)

TOKEN = "123456:secret-token-value"
API_KEY = "sk-ant-secret-key"
ADMIN_KEY = "admin-secret-0123456789abcdefghijklmnop"
ENCRYPTION_KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
DATABASE_URL = "postgresql://bot:db-password@neon.example/agent"
REQUIRED = {
    "TELEGRAM_BOT_TOKEN": TOKEN,
    "ANTHROPIC_API_KEY": API_KEY,
    "EVENTER_ADMIN_KEY": ADMIN_KEY,
    "TOKEN_ENCRYPTION_KEY": ENCRYPTION_KEY,
}


def test_reads_required_values_and_defaults() -> None:
    # Act
    settings = load_settings(REQUIRED)

    # Assert
    assert settings == Settings(
        telegram_bot_token=TOKEN,
        anthropic_api_key=API_KEY,
        eventer_admin_key=ADMIN_KEY,
        token_encryption_key=ENCRYPTION_KEY,
        owner_telegram_id=None,
        database_url=f"sqlite:///{DEFAULT_DATABASE_FILE}",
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
        "BOT_DATABASE_URL": DATABASE_URL,
    }

    # Act
    settings = load_settings(env)

    # Assert
    assert (
        settings.owner_telegram_id,
        settings.eventer_mcp_url,
        settings.model,
        settings.log_level,
        settings.database_url,
    ) == (123456789, "https://eventer.example.com/mcp", "claude-haiku-5-5", "DEBUG", DATABASE_URL)


@pytest.mark.parametrize(
    ("missing", "hint"),
    [
        ("TELEGRAM_BOT_TOKEN", "BotFather"),
        ("ANTHROPIC_API_KEY", "console.anthropic.com"),
        ("EVENTER_ADMIN_KEY", "secrets.token_urlsafe"),
        ("TOKEN_ENCRYPTION_KEY", "urlsafe_b64encode"),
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
    # Act + Assert
    settings = load_settings({**REQUIRED, "BOT_DATABASE_URL": DATABASE_URL})
    text = repr(settings)
    secrets = (TOKEN, API_KEY, ADMIN_KEY, ENCRYPTION_KEY, "db-password")
    assert [secret for secret in secrets if secret in text] == []


def test_a_short_admin_key_is_refused() -> None:
    # Act + Assert - eventer-mcp itself refuses keys under 32 characters
    with pytest.raises(ConfigError, match="at least 32 characters"):
        load_settings({**REQUIRED, "EVENTER_ADMIN_KEY": "short"})


@pytest.mark.parametrize("value", ["not-a-key", "a" * 44, ENCRYPTION_KEY[:-4]])
def test_a_broken_encryption_key_is_refused_without_showing_it(value: str) -> None:
    # Act
    with pytest.raises(ConfigError) as caught:
        load_settings({**REQUIRED, "TOKEN_ENCRYPTION_KEY": value})

    # Assert
    message = str(caught.value)
    assert ("not a valid key" in message, value in message) == (True, False)


HOSTED = {
    **REQUIRED,
    "WEBHOOK_URL": "https://eventer-agent.onrender.com",
    "WEBHOOK_SECRET": "w" * 40,
    "PORT": "10000",
    "BOT_DATABASE_URL": DATABASE_URL,
    "EVENTER_MCP_URL": "https://eventer-mcp.onrender.com/mcp",
    "OWNER_TELEGRAM_ID": "123456789",
}


def test_hosted_settings_are_read_and_the_secret_never_shown() -> None:
    # Act
    settings = load_settings(HOSTED)

    # Assert
    with check:
        assert (settings.require_hosted(), settings.port) == (
            ("https://eventer-agent.onrender.com", "w" * 40),
            10000,
        )
    with check:
        assert "w" * 40 not in repr(settings)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"WEBHOOK_URL": ""}, "WEBHOOK_URL .* and WEBHOOK_SECRET"),
        ({"WEBHOOK_SECRET": ""}, "WEBHOOK_URL .* and WEBHOOK_SECRET"),
        ({"BOT_DATABASE_URL": ""}, "BOT_DATABASE_URL = the Neon Postgres URL"),
        ({"BOT_DATABASE_URL": "sqlite:////tmp/agent.db"}, "BOT_DATABASE_URL = the Neon"),
        ({"EVENTER_MCP_URL": ""}, "EVENTER_MCP_URL = the hosted eventer-mcp"),
        ({"EVENTER_MCP_URL": "http://127.0.0.1:8000/mcp"}, "EVENTER_MCP_URL = the hosted"),
        ({"OWNER_TELEGRAM_ID": ""}, "OWNER_TELEGRAM_ID"),
    ],
    ids=["no_url", "no_secret", "no_db", "sqlite", "no_mcp", "local_mcp", "no_owner"],
)
def test_serve_refuses_the_local_defaults(change: dict[str, str], message: str) -> None:
    """On Render a missing setting must stop the start - not run on a disk that is wiped."""
    with pytest.raises(ConfigError, match=message):
        load_settings({**HOSTED, **change}).require_hosted()


def test_serve_lists_everything_missing_at_once() -> None:
    """One failed deploy shows every missing setting, not one per try."""
    with pytest.raises(ConfigError) as caught:
        load_settings(REQUIRED).require_hosted()

    names = ("WEBHOOK_URL", "BOT_DATABASE_URL", "EVENTER_MCP_URL", "OWNER_TELEGRAM_ID")
    assert [name in str(caught.value) for name in names] == [True] * 4


@pytest.mark.parametrize(
    "url", ["postgresql://u:p@neon/db", "postgres://u:p@neon/db", "postgresql+psycopg://u@h/db"]
)
def test_any_postgres_url_counts_as_hosted(url: str) -> None:
    load_settings({**HOSTED, "BOT_DATABASE_URL": url}).require_hosted()  # no error


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("WEBHOOK_URL", "http://eventer-agent.onrender.com", "must start with https://"),
        ("WEBHOOK_URL", "https://bot.example/telegram/webhook", "just the address"),
        ("WEBHOOK_URL", "https://bot.example?x=1", "just the address"),
        ("WEBHOOK_URL", "https://", "just the address"),
        ("WEBHOOK_SECRET", "short", "32-256 characters"),
        ("WEBHOOK_SECRET", "x" * 31 + "!", "32-256 characters"),
        ("PORT", "eighty", "PORT must be a number"),
        ("PORT", "70000", "PORT must be a number"),
    ],
    ids=["http", "path", "query", "no_host", "short_secret", "bad_char", "port_word", "port_range"],
)
def test_bad_webhook_settings_are_refused(name: str, value: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_settings({**REQUIRED, name: value})


@pytest.mark.parametrize("given", ["SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET"])
def test_spotify_needs_both_or_neither(given: str) -> None:
    with pytest.raises(ConfigError, match="both SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET"):
        load_settings({**REQUIRED, given: "value"})


def test_spotify_settings_are_read_and_the_secret_never_shown() -> None:
    settings = load_settings(
        {**REQUIRED, "SPOTIFY_CLIENT_ID": "the-id", "SPOTIFY_CLIENT_SECRET": "the-spotify-secret"}
    )

    assert (settings.spotify_client_id, "the-spotify-secret" in repr(settings)) == ("the-id", False)


def test_the_cron_secret_is_read_and_never_shown() -> None:
    settings = load_settings({**REQUIRED, "CRON_SECRET": "s" * 40})

    assert (settings.cron_secret, "s" * 40 in repr(settings)) == ("s" * 40, False)


def test_a_short_cron_secret_is_refused() -> None:
    with pytest.raises(ConfigError, match="CRON_SECRET must be 32-256"):
        load_settings({**REQUIRED, "CRON_SECRET": "short"})
