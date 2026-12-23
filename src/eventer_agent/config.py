"""Settings from environment variables (locally: the .env file, via `uv run --env-file .env`).

Secrets live only in the environment, never in code or git. Error messages name the
missing variable but never print a secret's value.
"""

import binascii
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_MCP_URL = "http://127.0.0.1:8000/mcp"  # eventer-mcp run --transport http (local)
DEFAULT_DATABASE_FILE = Path.home() / ".eventer-agent" / "agent.db"  # local SQLite
MIN_ADMIN_KEY_LENGTH = 32  # eventer-mcp refuses shorter keys
# Telegram's rule for setWebhook's secret_token: 1-256 of A-Z a-z 0-9 _ -. We ask 32+.
WEBHOOK_SECRET = re.compile(r"[A-Za-z0-9_-]{32,256}")
DEFAULT_PORT = 8000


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
    # Hosted (`eventer-agent serve`) only: the bot's public https address (Telegram pushes
    # updates to <it>/telegram/webhook), the secret Telegram sends back with each update,
    # and the port to listen on (Render sets PORT).
    webhook_url: str | None = None
    webhook_secret: str | None = field(default=None, repr=False)
    port: int = DEFAULT_PORT
    # S1, optional: the bot's Spotify app (developer.spotify.com). Both or neither; without
    # them there are no music tools.
    spotify_client_id: str | None = None
    spotify_client_secret: str | None = field(default=None, repr=False)
    # B9, optional: the secret cron-job.org sends to POST /cron/daily (the daily reminders).
    # Without it the endpoint doesn't exist.
    cron_secret: str | None = field(default=None, repr=False)

    def require_hosted(self) -> tuple[str, str]:
        """(public URL, secret) for `serve`, or ONE ConfigError listing everything missing.

        `serve` refuses the local defaults instead of starting with them: on Render a
        missing or misspelled setting would otherwise run quietly - SQLite on Render's
        temporary disk (every account, history and sign-up gone at the next sleep or
        deploy; the guests' eventer users left without anyone holding their tokens), or a
        local eventer-mcp (every answer fails)."""
        problems = []
        if self.webhook_url is None or self.webhook_secret is None:
            problems.append(
                "WEBHOOK_URL (the bot's public https address, e.g. "
                "https://eventer-agent.onrender.com) and WEBHOOK_SECRET. "
                f"{HOW_TO_MAKE_WEBHOOK_SECRET}"
            )
        if not _is_postgres(self.database_url):
            problems.append(
                "BOT_DATABASE_URL = the Neon Postgres URL (postgresql://...). Without it the "
                "bot keeps everything in a file on Render's temporary disk, wiped whenever "
                "the service sleeps or is redeployed."
            )
        if not self.eventer_mcp_url.startswith("https://"):
            problems.append(
                "EVENTER_MCP_URL = the hosted eventer-mcp (https://eventer-mcp.onrender.com/mcp)."
            )
        if self.owner_telegram_id is None:
            problems.append(
                "OWNER_TELEGRAM_ID (your numeric Telegram id): without it nobody can create "
                "an event."
            )
        if problems or self.webhook_url is None or self.webhook_secret is None:
            raise ConfigError("`serve` needs " + " Also ".join(problems))
        return self.webhook_url, self.webhook_secret


def _is_postgres(database_url: str) -> bool:
    scheme = database_url.split(":", 1)[0].split("+", 1)[0]  # postgresql+psycopg -> postgresql
    return scheme in ("postgres", "postgresql")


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


HOW_TO_MAKE_WEBHOOK_SECRET = (
    'Make the secret with: python -c "import secrets; print(secrets.token_urlsafe(32))".'
)


def _webhook(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    url, secret = _get(env, "WEBHOOK_URL"), _get(env, "WEBHOOK_SECRET")
    if url is not None and not url.startswith("https://"):
        raise ConfigError("WEBHOOK_URL must start with https:// (Telegram only pushes to https).")
    if url is not None:
        parts = urlsplit(url)
        if not parts.netloc or parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ConfigError(
                "WEBHOOK_URL must be just the address, e.g. https://eventer-agent.onrender.com "
                "- the bot adds /telegram/webhook itself."
            )
    if secret is not None and not WEBHOOK_SECRET.fullmatch(secret):
        raise ConfigError(
            "WEBHOOK_SECRET must be 32-256 characters of A-Z a-z 0-9 _ - (Telegram's rule). "
            + HOW_TO_MAKE_WEBHOOK_SECRET
        )
    return url, secret


def _port(env: Mapping[str, str]) -> int:
    raw = _get(env, "PORT")
    if raw is None:
        return DEFAULT_PORT
    if not raw.isdecimal() or not 0 < int(raw) < 65536:
        raise ConfigError("PORT must be a number from 1 to 65535.")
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
    webhook_url, webhook_secret = _webhook(env)
    spotify_id, spotify_secret = _get(env, "SPOTIFY_CLIENT_ID"), _get(env, "SPOTIFY_CLIENT_SECRET")
    if (spotify_id is None) != (spotify_secret is None):
        raise ConfigError(
            "Set both SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET (your app on "
            "developer.spotify.com), or neither (no music tools)."
        )
    cron_secret = _get(env, "CRON_SECRET")
    if cron_secret is not None and not WEBHOOK_SECRET.fullmatch(cron_secret):
        raise ConfigError(
            "CRON_SECRET must be 32-256 characters of A-Z a-z 0-9 _ -. "
            + HOW_TO_MAKE_WEBHOOK_SECRET
        )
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
        webhook_url=webhook_url,
        webhook_secret=webhook_secret,
        port=_port(env),
        spotify_client_id=spotify_id,
        spotify_client_secret=spotify_secret,
        cron_secret=cron_secret,
    )
