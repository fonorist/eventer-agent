"""Command line: `eventer-agent run` starts the bot.

Locally it uses polling (asks Telegram for new messages in a loop: no public URL
needed). Production switches to a webhook in B5.
"""

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence

from eventer_agent import __version__
from eventer_agent.bot.application import build_application
from eventer_agent.config import ConfigError, Settings, load_settings

# httpx logs every request URL at INFO, and Telegram's URLs contain the bot token
# (https://api.telegram.org/bot<TOKEN>/...). Keep these loggers at WARNING so the
# token never lands in a log.
NOISY_LOGGERS = ("httpx", "httpcore")


def setup_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def run(settings: Settings) -> None:
    """Start the bot and poll until Ctrl+C."""
    setup_logging(settings)
    logging.getLogger(__name__).info("eventer-agent %s starting (polling)", __version__)
    build_application(settings).run_polling()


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
