"""Command line: `eventer-agent run` (local, polling) or `eventer-agent serve` (hosted,
webhook) starts the bot.

Locally it uses polling (asks Telegram for new messages in a loop: no public URL
needed). Production switches to a webhook in B5.
"""

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from typing import cast

import anthropic
import uvicorn
from telegram import Bot
from telegram.error import InvalidToken, TelegramError

from eventer_agent import __version__
from eventer_agent.accounts import DbAccounts
from eventer_agent.agent.conversation import Conversation
from eventer_agent.agent.loop import Agent, MessagesApi
from eventer_agent.bot.application import build_application
from eventer_agent.config import ConfigError, Settings, load_settings
from eventer_agent.crypto import TokenBox
from eventer_agent.db import init_db, make_engine
from eventer_agent.front import Front
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.keep_warm import KeepWarm
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.history_store import DbHistory
from eventer_agent.web import build_web_app

# HTTP libraries log every request URL at INFO, and Telegram's URLs contain the bot
# token (https://api.telegram.org/bot<TOKEN>/...). Keep them at WARNING so no token
# lands in a log. httpx = Telegram + Anthropic, httpx2 = the MCP client.
NOISY_LOGGERS = ("httpx", "httpcore", "httpx2", "httpcore2")
CLAUDE_TIMEOUT_SECONDS = 60.0  # one Claude call; the whole answer has its own limit


def setup_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


TOKEN_REJECTED = (
    "TELEGRAM_BOT_TOKEN was rejected by Telegram. Check it with @BotFather "
    "(/mybots -> API Token), put it in .env and start again."
)


async def bot_username(telegram_token: str) -> str | None:
    """The bot's @username (Telegram getMe), for invite links t.me/<username>?start=<code>.
    A rejected token is raised (the bot can't run); a network failure gives None - the bot
    still starts, and Claude then tells guests to send the code instead of a link."""
    try:
        async with Bot(telegram_token) as bot:
            return bot.username
    except InvalidToken:
        raise
    except TelegramError as error:  # never str(error): it can carry the token
        logging.getLogger(__name__).warning(
            "bot username unknown (invite links without t.me): error=%s", type(error).__name__
        )
        return None


def build_front(settings: Settings, *, bot_username: str | None = None) -> Front:
    """Everything the bot needs, wired together. Creates missing database tables."""
    engine = make_engine(settings.database_url)
    init_db(engine)
    accounts = DbAccounts(engine, TokenBox(settings.token_encryption_key))
    history = DbHistory(engine)
    gateway = McpGateway(settings.eventer_mcp_url)
    return Front(
        accounts=accounts,
        history=history,
        conversation=Conversation(_agent(settings, gateway, bot_username), history=history),
        admin=AdminClient(settings.eventer_mcp_url, settings.eventer_admin_key),
        gateway=gateway,
        owner_id=settings.owner_telegram_id,
    )


def _agent(settings: Settings, gateway: McpGateway, bot_username: str | None) -> Agent:
    # The SDK's default timeout is 10 minutes per request; one answer makes up to 8 calls.
    client = anthropic.AsyncAnthropic(
        api_key=settings.anthropic_api_key,
        timeout=CLAUDE_TIMEOUT_SECONDS,
        max_retries=2,  # retries rate limits / overload with backoff
    )
    return Agent(
        # cast: the SDK's create() is overloaded (streaming or not), which a Protocol can't
        # spell out; the loop only uses the non-streaming form.
        cast(MessagesApi, client.messages),
        gateway,
        model=settings.model,
        bot_username=bot_username,
    )


def run(settings: Settings) -> None:
    """Start the bot and poll until Ctrl+C."""
    setup_logging(settings)
    log = logging.getLogger(__name__)
    log.info(
        "eventer-agent %s starting (polling; model %s; eventer-mcp at %s)",
        __version__,
        settings.model,
        settings.eventer_mcp_url,
    )
    if settings.owner_telegram_id is None:
        log.warning(
            "OWNER_TELEGRAM_ID is not set: nobody can sign up without an invite link, so "
            "nobody can create an event. Write to the bot - it tells you your id - then put "
            "it in .env and restart."
        )
    username = asyncio.run(bot_username(settings.telegram_bot_token))
    front = build_front(settings, bot_username=username)
    build_application(settings.telegram_bot_token, front).run_polling()


def serve(settings: Settings) -> None:
    """The hosted bot (Render): a webhook web app on PORT, until stopped."""
    public_url, secret = settings.require_webhook()
    setup_logging(settings)
    log = logging.getLogger(__name__)
    log.info(
        "eventer-agent %s serving (webhook; model %s; eventer-mcp at %s)",
        __version__,
        settings.model,
        settings.eventer_mcp_url,
    )
    username = asyncio.run(bot_username(settings.telegram_bot_token))
    front = build_front(settings, bot_username=username)
    application = build_application(settings.telegram_bot_token, front)
    web = build_web_app(
        application,
        public_url=public_url,
        secret=secret,
        keep_warm=KeepWarm(settings.eventer_mcp_url),
    )
    # log_level warning: no access log line per update (nothing private in it, but noise).
    uvicorn.run(web, host="0.0.0.0", port=settings.port, log_level="warning")  # noqa: S104


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eventer-agent", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="start the bot (polling; local)")
    commands.add_parser("serve", help="start the hosted bot (webhook; needs WEBHOOK_URL)")
    command = parser.parse_args(argv).command

    try:
        settings = load_settings(os.environ if env is None else env)
    except ConfigError as error:
        print(f"eventer-agent: {error}", file=sys.stderr)
        return 2
    try:
        (serve if command == "serve" else run)(settings)
    except ConfigError as error:
        print(f"eventer-agent: {error}", file=sys.stderr)
        return 2
    except InvalidToken:
        # Never print the exception: python-telegram-bot puts the token in its text.
        print(f"eventer-agent: {TOKEN_REJECTED}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
