"""Settings from environment variables (locally: the .env file, via `uv run --env-file .env`).

Secrets live only in the environment, never in code or git. Error messages name the
missing variable but never print a secret's value.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


class ConfigError(ValueError):
    """A setting is missing or wrong. The message says how to fix it."""


@dataclass(frozen=True)
class Settings:
    # repr=False: printing or logging Settings never shows the token.
    telegram_bot_token: str = field(repr=False)
    log_level: str = "INFO"


def _get(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name, "").strip()
    return value or None


def load_settings(env: Mapping[str, str]) -> Settings:
    """Read and check the settings. Raises ConfigError with a fix-it message."""
    token = _get(env, "TELEGRAM_BOT_TOKEN")
    if token is None:
        raise ConfigError(
            "TELEGRAM_BOT_TOKEN is not set. Get it from @BotFather and put it in .env "
            "(see .env.example), then run: uv run --env-file .env eventer-agent run"
        )
    log_level = (_get(env, "LOG_LEVEL") or "INFO").upper()
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}.")
    return Settings(telegram_bot_token=token, log_level=log_level)
