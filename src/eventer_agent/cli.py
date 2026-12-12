"""Command line: `eventer-agent run` starts the bot.

Locally it uses polling (asks Telegram for new messages in a loop: no public URL
needed). Production switches to a webhook in B5.
"""

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from typing import cast

import anthropic

from eventer_agent import __version__
from eventer_agent.accounts import SingleOwner
from eventer_agent.agent.conversation import Conversation
from eventer_agent.agent.loop import Agent, MessagesApi
from eventer_agent.bot.application import build_application
from eventer_agent.config import ConfigError, Settings, load_settings
from eventer_agent.gateway.mcp_client import McpGateway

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


def build_accounts(settings: Settings) -> SingleOwner:
    return SingleOwner(token=settings.eventer_token, owner_id=settings.owner_telegram_id)


def build_conversation(settings: Settings) -> Conversation:
    # The SDK's default timeout is 10 minutes per request; one answer makes up to 8 calls.
    client = anthropic.AsyncAnthropic(
        api_key=settings.anthropic_api_key,
        timeout=CLAUDE_TIMEOUT_SECONDS,
        max_retries=2,  # retries rate limits / overload with backoff
    )
    agent = Agent(
        # cast: the SDK's create() is overloaded (streaming or not), which a Protocol can't
        # spell out; the loop only uses the non-streaming form.
        cast(MessagesApi, client.messages),
        McpGateway(settings.eventer_mcp_url),
        model=settings.model,
    )
    return Conversation(agent, build_accounts(settings))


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
            "OWNER_TELEGRAM_ID is not set: the bot answers nobody. Write to the bot - it "
            "tells you your id - then put it in .env and restart."
        )
    build_application(settings.telegram_bot_token, build_conversation(settings)).run_polling()


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eventer-agent", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="start the bot (polling)")
    parser.parse_args(argv)

    try:
        settings = load_settings(os.environ if env is None else env)
    except ConfigError as error:
        print(f"eventer-agent: {error}", file=sys.stderr)
        return 2
    run(settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
