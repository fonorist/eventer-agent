"""Settings from environment variables (locally: the .env file, via `uv run --env-file .env`).

Secrets live only in the environment, never in code or git. Error messages name the
missing variable but never print a secret's value.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_MCP_URL = "http://127.0.0.1:8000/mcp"  # eventer-mcp run --transport http (local)


class ConfigError(ValueError):
    """A setting is missing or wrong. The message says how to fix it."""


@dataclass(frozen=True)
class Settings:
    # repr=False on every secret: printing or logging Settings never shows them.
    telegram_bot_token: str = field(repr=False)
    anthropic_api_key: str = field(repr=False)
    # B1 (until accounts in B2): every message acts as this ONE eventer user, and only
    # the Telegram user OWNER_TELEGRAM_ID may talk to the bot - nobody else can use
    # George's eventer account or spend his API credit.
    eventer_token: str = field(repr=False)
    owner_telegram_id: int | None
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
        return None  # nobody may chat yet; the bot tells each person their id
    if not raw.isdecimal():  # not isdigit(): "²" is a digit, but int("²") fails
        raise ConfigError("OWNER_TELEGRAM_ID must be your numeric Telegram user id.")
    return int(raw)


def load_settings(env: Mapping[str, str]) -> Settings:
    """Read and check the settings. Raises ConfigError with a fix-it message."""
    token = _require(env, "TELEGRAM_BOT_TOKEN", "Get it from @BotFather.")
    api_key = _require(env, "ANTHROPIC_API_KEY", "Make one in console.anthropic.com.")
    eventer_token = _require(
        env,
        "EVENTER_TOKEN",
        "Make one in the eventer-mcp folder with: uv run eventer-mcp user create --name <you>.",
    )
    log_level = (_get(env, "LOG_LEVEL") or "INFO").upper()
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}.")
    return Settings(
        telegram_bot_token=token,
        anthropic_api_key=api_key,
        eventer_token=eventer_token,
        owner_telegram_id=_owner_id(env),
        eventer_mcp_url=_get(env, "EVENTER_MCP_URL") or DEFAULT_MCP_URL,
        model=_get(env, "MODEL") or DEFAULT_MODEL,
        log_level=log_level,
    )
