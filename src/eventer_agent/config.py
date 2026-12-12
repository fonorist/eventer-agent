"""Settings from environment variables (locally: the .env file, via `uv run --env-file .env`).

Secrets live only in the environment, never in code or git. Error messages name the
missing variable but never print a secret's value.
"""

import binascii
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_MCP_URL = "http://127.0.0.1:8000/mcp"  # eventer-mcp run --transport http (local)
DEFAULT_DATABASE_FILE = Path.home() / ".eventer-agent" / "agent.db"  # local SQLite
MIN_ADMIN_KEY_LENGTH = 32  # eventer-mcp refuses shorter keys


class ConfigError(ValueError):
    """A setting is missing or wrong. The message says how to fix it."""


@dataclass(frozen=True)
class Settings:
    # repr=False on every secret: printing or logging Settings never shows them.
    telegram_bot_token: str = field(repr=False)
    anthropic_api_key: str = field(repr=False)
    # Creates one eventer user per guest (POST /admin/users). Same value as on eventer-mcp.
    eventer_admin_key: str = field(repr=False)
    # Encrypts the guests' eventer tokens in our database (a Fernet key). Losing it in
    # production = every guest has to join again.
    token_encryption_key: str = field(repr=False)
    # The one Telegram user who may sign up WITHOUT an invite link (the host, to create
    # the event). Everyone else needs an invite - nobody else spends the API credit.
    owner_telegram_id: int | None
    # SQLAlchemy URL; may hold a password (Neon), so it's a secret too.
    database_url: str = field(repr=False, default=f"sqlite:///{DEFAULT_DATABASE_FILE}")
    eventer_mcp_url: str = DEFAULT_MCP_URL
    model: str = DEFAULT_MODEL
    log_level: str = "INFO"


def _get(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name, "").strip()
    return value or None


def _require(env: Mapping[str, str], name: str, how: str) -> str:
    value = _get(env, name)
    if value is None:
        raise ConfigError(
            f"{name} is not set. {how} Put it in .env (see .env.example), then run: "
            "uv run --env-file .env eventer-agent run"
        )
    return value


def _owner_id(env: Mapping[str, str]) -> int | None:
    raw = _get(env, "OWNER_TELEGRAM_ID")
    if raw is None:
        return None  # nobody may sign up without an invite; the bot tells each person their id
    if not raw.isdecimal():  # not isdigit(): "²" is a digit, but int("²") fails
        raise ConfigError("OWNER_TELEGRAM_ID must be your numeric Telegram user id.")
    return int(raw)


HOW_TO_MAKE_ENCRYPTION_KEY = (
    'Make one with: python -c "import base64, os; '
    'print(base64.urlsafe_b64encode(os.urandom(32)).decode())".'
)


def _check_encryption_key(key: str) -> None:
    try:
        Fernet(key)
    except (ValueError, binascii.Error):  # never echo the value: it's a secret
        raise ConfigError(
            f"TOKEN_ENCRYPTION_KEY is not a valid key (44 characters). {HOW_TO_MAKE_ENCRYPTION_KEY}"
        ) from None


def load_settings(env: Mapping[str, str]) -> Settings:
    """Read and check the settings. Raises ConfigError with a fix-it message."""
    token = _require(env, "TELEGRAM_BOT_TOKEN", "Get it from @BotFather.")
    api_key = _require(env, "ANTHROPIC_API_KEY", "Make one in console.anthropic.com.")
    admin_key = _require(
        env,
        "EVENTER_ADMIN_KEY",
        'Make one with: python -c "import secrets; print(secrets.token_urlsafe(32))" '
        "and give eventer-mcp the same value.",
    )
    if len(admin_key) < MIN_ADMIN_KEY_LENGTH:
        raise ConfigError(f"EVENTER_ADMIN_KEY must be at least {MIN_ADMIN_KEY_LENGTH} characters.")
    encryption_key = _require(env, "TOKEN_ENCRYPTION_KEY", HOW_TO_MAKE_ENCRYPTION_KEY)
    _check_encryption_key(encryption_key)
    log_level = (_get(env, "LOG_LEVEL") or "INFO").upper()
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}.")
    return Settings(
        telegram_bot_token=token,
        anthropic_api_key=api_key,
        eventer_admin_key=admin_key,
        token_encryption_key=encryption_key,
        owner_telegram_id=_owner_id(env),
        database_url=_get(env, "BOT_DATABASE_URL") or f"sqlite:///{DEFAULT_DATABASE_FILE}",
        eventer_mcp_url=_get(env, "EVENTER_MCP_URL") or DEFAULT_MCP_URL,
        model=_get(env, "MODEL") or DEFAULT_MODEL,
        log_level=log_level,
    )
