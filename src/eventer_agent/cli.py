"""Command line: `eventer-agent run` (local, polling) or `eventer-agent serve` (hosted,
webhook) starts the bot.

`run` polls (asks Telegram for new messages in a loop: no public URL needed) - with the DEV
bot's token: polling would switch off the hosted bot's webhook, so `run` refuses a token
that has one. `serve` is the hosted bot on Render (web.py).
"""

import argparse
import asyncio
import contextlib
import logging
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import cast

import anthropic
import uvicorn
from sqlalchemy import Engine
from telegram import Bot
from telegram.error import InvalidToken, TelegramError
from telegram.ext import Application

from eventer_agent import __version__
from eventer_agent.accounts import DbAccounts
from eventer_agent.actions import DbActions
from eventer_agent.agent.conversation import Conversation
from eventer_agent.agent.errors import where
from eventer_agent.agent.loop import Agent, MessagesApi
from eventer_agent.agent.prompts import today_in_israel
from eventer_agent.agent.texts import TEXTS, Lang
from eventer_agent.announce import Announcer
from eventer_agent.bot.application import ALLOWED_UPDATES, build_application
from eventer_agent.config import ConfigError, Settings, load_settings
from eventer_agent.crypto import TokenBox
from eventer_agent.db import init_db, make_engine
from eventer_agent.front import Front
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.keep_warm import KeepWarm
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.history_store import DbHistory
from eventer_agent.hosting.new_event import DbDrafts
from eventer_agent.music.connect import (
    CALLBACK_PATH,
    LOCAL_CALLBACK_HOST,
    LOCAL_CALLBACK_PORT,
    SpotifyConnect,
)
from eventer_agent.music.desk import MusicDesk
from eventer_agent.music.links import LinkReader
from eventer_agent.music.spotify import Spotify
from eventer_agent.music.tools import MusicTools
from eventer_agent.reminders import Reminders
from eventer_agent.usage import DbUsage
from eventer_agent.web import build_local_callback_app, build_web_app

# HTTP libraries log every request URL at INFO, and Telegram's URLs contain the bot
# token (https://api.telegram.org/bot<TOKEN>/...). Keep them at WARNING so no token
# lands in a log. httpx = Telegram + Anthropic, httpx2 = the MCP client.
NOISY_LOGGERS = ("httpx", "httpcore", "httpx2", "httpcore2")
CLAUDE_TIMEOUT_SECONDS = 60.0  # one Claude call; the whole answer has its own limit


class NoErrorText(logging.Filter):
    """The last guard for "errors are logged by type and place, never as text".

    A record that carries an exception (a library's log.exception, uvicorn's "Exception in
    ASGI application", asyncio's "Task exception was never retrieved") keeps only the first
    line of its format string, with the placeholders blanked, plus the error's type and
    place. Its arguments, text and traceback are dropped: libraries fill the error itself
    or the whole Update into them (python-telegram-bot: "Fetching updates was aborted due
    to %r", "...for update %s"; asyncio builds the error's repr into the message), and
    those can hold the bot token or a guest's words. A message that IS a traceback (uvicorn
    prints a failed startup that way) is replaced; our own line before it says what failed.
    Records without an exception are left alone: our own lines already log errors by type.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[1] if record.exc_info else None
        if error is not None:
            first_line = str(record.msg).split("\n", 1)[0]
            what = PLACEHOLDER.sub("…", first_line)
            record.msg = f"{what} error={type(error).__name__} at {where(error)}"
            record.args = None
        elif isinstance(record.msg, str) and record.msg.startswith(TRACEBACK):
            record.msg = "(traceback hidden: errors are logged by type and place)"
            record.args = None
        record.exc_info = record.exc_text = record.stack_info = None
        return True


TRACEBACK = "Traceback (most recent call last)"
# A %-style placeholder (%s, %r, %(name)s, %.2f ...) or a literal %%.
PLACEHOLDER = re.compile(r"%(?:\([^)]*\))?[-#0 +]*(?:\d+|\*)?(?:\.\d+)?[a-zA-Z%]")


def setup_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, NoErrorText) for f in handler.filters):
            handler.addFilter(NoErrorText())
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


TOKEN_REJECTED = (
    "TELEGRAM_BOT_TOKEN was rejected by Telegram. Check it with @BotFather "
    "(/mybots -> API Token), put it in .env and start again."
)
TELEGRAM_UNREACHABLE = "couldn't reach Telegram ({error}). Check the connection and start again."
HOSTED_TOKEN = (
    "this TELEGRAM_BOT_TOKEN belongs to the hosted bot: Telegram sends its messages to a "
    "webhook (Render), and polling would switch that off. Locally, put the DEV bot's token "
    "in .env. (To take the real bot back from Render on purpose: suspend the Render "
    "service, then delete its webhook.)"
)


@dataclass(frozen=True)
class TelegramCheck:
    username: str  # for invite links t.me/<username>?start=<code>
    webhook_url: str  # where Telegram pushes this bot's updates; "" = nowhere (polling)


async def check_telegram(telegram_token: str) -> TelegramCheck:
    """Asks Telegram who the bot is (getMe) and where its updates go (getWebhookInfo),
    before anything starts. Failures are raised, never swallowed: a bot without its
    username would run all day without invite links. main() turns them into a fixed
    message (an error's text can carry the token)."""
    async with Bot(telegram_token) as bot:
        info = await bot.get_webhook_info()
        return TelegramCheck(username=bot.username, webhook_url=info.url)


@dataclass(frozen=True)
class Parts:
    """What the front desk and the daily reminders share: ONE database pool and ONE
    eventer-mcp gateway (its tool list cached once) - review."""

    engine: Engine
    box: TokenBox
    accounts: DbAccounts
    history: DbHistory
    gateway: McpGateway


def build_parts(settings: Settings) -> Parts:
    """The database (missing tables created) and the eventer-mcp gateway."""
    engine = make_engine(settings.database_url)
    init_db(engine)
    box = TokenBox(settings.token_encryption_key)
    return Parts(
        engine,
        box,
        DbAccounts(engine, box),
        DbHistory(engine),
        McpGateway(settings.eventer_mcp_url),
    )


def build_front(
    settings: Settings, *, bot_username: str | None = None, parts: Parts | None = None
) -> Front:
    """Everything the bot needs, wired together. Creates missing database tables."""
    parts = parts or build_parts(settings)
    engine, box, accounts, history, gateway = (
        parts.engine,
        parts.box,
        parts.accounts,
        parts.history,
        parts.gateway,
    )
    music, connect = _music(settings, engine, box, accounts, gateway)
    agent = _agent(settings, gateway, bot_username, music)
    return Front(
        accounts=accounts,
        history=history,
        conversation=Conversation(agent, history=history),
        admin=AdminClient(settings.eventer_mcp_url, settings.eventer_admin_key),
        gateway=gateway,
        usage=DbUsage(engine, model=settings.model),
        actions=DbActions(engine),
        owner_id=settings.owner_telegram_id,
        spotify_connect=connect,
        music=music is not None,
        bot_username=bot_username,
        drafts=DbDrafts(engine),
    )


def _music(
    settings: Settings,
    engine: Engine,
    box: TokenBox,
    accounts: DbAccounts,
    gateway: McpGateway,
) -> tuple[MusicTools | None, SpotifyConnect | None]:
    """S1, when the Spotify app is set: the music tools and the /spotify login (hosted:
    the public callback page; local: the host pastes the address back)."""
    if settings.spotify_client_id is None or settings.spotify_client_secret is None:
        return None, None
    spotify = Spotify(settings.spotify_client_id, settings.spotify_client_secret)
    links = LinkReader()
    desk = MusicDesk(engine, box, spotify, links.title, expand=links.expand)
    connect = SpotifyConnect(
        spotify, desk, settings.webhook_url, settings.spotify_client_secret, gateway=gateway
    )
    owner_id = settings.owner_telegram_id

    async def owner_token() -> str | None:
        # The host's own eventer token: music only for parties he's in (music/tools.py)
        account = None if owner_id is None else await accounts.account_for(owner_id)
        return account.token if account else None

    return MusicTools(desk, gateway, owner_token), connect


def _agent(
    settings: Settings,
    gateway: McpGateway,
    bot_username: str | None,
    music: MusicTools | None = None,
) -> Agent:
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
        local_tools=music,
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
    telegram = asyncio.run(check_telegram(settings.telegram_bot_token))
    if telegram.webhook_url:
        raise ConfigError(HOSTED_TOKEN)
    front = build_front(settings, bot_username=telegram.username)
    application = build_application(settings.telegram_bot_token, front)
    if front.spotify_connect is not None:
        _tell_when_connected(application, front.spotify_connect)
        if front.spotify_connect.local:
            _serve_local_callback(application, front.spotify_connect)
    application.run_polling(allowed_updates=ALLOWED_UPDATES)


def _tell_when_connected(application: Application, connect: SpotifyConnect) -> None:
    """After the Spotify login lands (on the page), the host hears it in Telegram too."""

    async def notify(chat_id: int, lang: Lang) -> None:
        await application.bot.send_message(chat_id=chat_id, text=TEXTS[lang].spotify_connected)

    connect.tell_with(notify)


def _serve_local_callback(application: Application, connect: SpotifyConnect) -> None:
    """While the local bot polls, listen on 127.0.0.1:8888 for Spotify's redirect, so
    /spotify connects with no pasting. Only this one page, only on this computer. If the
    port is taken, the bot still runs (and a pasted address still connects)."""
    log = logging.getLogger(__name__)
    host, port = LOCAL_CALLBACK_HOST, LOCAL_CALLBACK_PORT
    config = uvicorn.Config(
        build_local_callback_app(connect),
        host=host,
        port=port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    # Ctrl+C: uvicorn catches it while serving, stops, then raises it again for PTB.
    started_menu = application.post_init
    tasks: list[asyncio.Task[None]] = []

    async def start(app: Application) -> None:
        if started_menu is not None:
            await started_menu(app)
        tasks.append(asyncio.get_running_loop().create_task(_serve_quietly(server)))
        log.info("spotify login page at http://%s:%s%s", host, port, CALLBACK_PATH)

    async def stop(app: Application) -> None:
        server.should_exit = True
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    application.post_init = start
    application.post_shutdown = stop


async def _serve_quietly(server: uvicorn.Server) -> None:
    try:
        await server.serve()
    except (OSError, SystemExit) as error:  # the port is taken: pasting still works
        logging.getLogger(__name__).warning(
            "spotify login page not started: error=%s", type(error).__name__
        )


def serve(settings: Settings) -> None:
    """The hosted bot (Render): a webhook web app on PORT, until stopped."""
    public_url, secret = settings.require_hosted()
    setup_logging(settings)
    log = logging.getLogger(__name__)
    log.info(
        "eventer-agent %s serving (webhook; model %s; eventer-mcp at %s)",
        __version__,
        settings.model,
        settings.eventer_mcp_url,
    )
    telegram = asyncio.run(check_telegram(settings.telegram_bot_token))
    parts = build_parts(settings)
    front = build_front(settings, bot_username=telegram.username, parts=parts)
    application = build_application(settings.telegram_bot_token, front)
    if front.spotify_connect is not None:
        _tell_when_connected(application, front.spotify_connect)
    web = build_web_app(
        application,
        public_url=public_url,
        secret=secret,
        keep_warm=KeepWarm(settings.eventer_mcp_url),
        spotify_connect=front.spotify_connect,
        reminders=build_reminders(settings, parts),  # its own clock: 10:00 Israel
        announcer=build_announcer(settings, parts),  # this version's patch notes, once
        cron_secret=settings.cron_secret,
    )
    # log_config None: uvicorn logs through our handler (NoErrorText). No access log: a line
    # per update is noise (nothing private in it).
    uvicorn.run(
        web,
        host="0.0.0.0",  # all interfaces: Render forwards to the container
        port=settings.port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )


def build_reminders(settings: Settings, parts: Parts | None = None) -> Reminders:
    """B9's daily reminders over the bot's database and eventer-mcp (the same parts as the
    front desk's when given). A sent reminder goes into the person's history."""
    parts = parts or build_parts(settings)
    return Reminders(parts.engine, parts.accounts, parts.gateway, parts.history)


def build_announcer(settings: Settings, parts: Parts | None = None) -> Announcer:
    """The newest release's patch notes to everyone in an event (announce.py)."""
    parts = parts or build_parts(settings)
    return Announcer(
        parts.engine,
        parts.accounts,
        parts.gateway,
        parts.history,
        owner_id=settings.owner_telegram_id,
    )


def announce(settings: Settings, *, send: bool) -> None:
    """`eventer-agent announce`: who gets this version's patch notes - printed (default,
    nothing sent or noted), or really sent with --send (locally: the DEV bot)."""
    setup_logging(settings)
    announcer = build_announcer(settings)

    async def go() -> None:
        if not send:
            found, unread = await announcer.due()
            for due in found:
                versions = ", ".join(due.versions)
                print(f"--- {versions} -> {due.member.telegram_user_id} ({due.member.lang})")
                print(f"{due.text}\n")
            print(
                f"{len(found)} person(s) get the {__version__} notes; {unread} not read. "
                "Nothing sent."
            )
            return
        async with Bot(settings.telegram_bot_token) as bot:

            async def deliver(chat_id: int, text: str) -> None:
                await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")

            result = await announcer.run(deliver)
            print(f"sent {result.sent}, already sent {result.already}, failed {result.failed}")

    asyncio.run(go())


def remind(settings: Settings, day: date, *, send: bool) -> None:
    """`eventer-agent remind`: what the daily run sends on `day` - printed (the default,
    nothing sent, nothing noted), or really sent with --send (locally: the DEV bot)."""
    setup_logging(settings)
    reminders = build_reminders(settings)

    async def go() -> None:
        if not send:
            found, unread = await reminders.due(day)
            for reminder in found:
                print(f"--- {reminder.kind} -> {reminder.telegram_user_id}\n{reminder.text}\n")
            print(f"{len(found)} reminder(s) for {day}; {unread} person(s) not read. Nothing sent.")
            return
        async with Bot(settings.telegram_bot_token) as bot:

            async def deliver(chat_id: int, text: str) -> None:
                await bot.send_message(chat_id=chat_id, text=text)

            result = await reminders.run(day, deliver)
            print(f"sent {result.sent}, already sent {result.already}, failed {result.failed}")

    asyncio.run(go())


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eventer-agent", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="start the bot (polling; local)")
    commands.add_parser("serve", help="start the hosted bot (webhook; needs WEBHOOK_URL)")
    reminding = commands.add_parser("remind", help="show (or --send) the daily reminders")
    reminding.add_argument("--date", type=date.fromisoformat, help="YYYY-MM-DD (default: today)")
    reminding.add_argument("--send", action="store_true", help="really send them")
    announcing = commands.add_parser("announce", help="show (or --send) this version's notes")
    announcing.add_argument("--send", action="store_true", help="really send them")
    args = parser.parse_args(argv)
    command = args.command

    try:
        settings = load_settings(os.environ if env is None else env)
    except ConfigError as error:
        print(f"eventer-agent: {error}", file=sys.stderr)
        return 2
    try:
        if command == "remind":
            remind(settings, args.date or today_in_israel(), send=args.send)
        elif command == "announce":
            announce(settings, send=args.send)
        else:
            (serve if command == "serve" else run)(settings)
    except ConfigError as error:
        print(f"eventer-agent: {error}", file=sys.stderr)
        return 2
    except InvalidToken:
        # Never print the exception: python-telegram-bot puts the token in its text.
        print(f"eventer-agent: {TOKEN_REJECTED}", file=sys.stderr)
        return 2
    except TelegramError as error:  # getMe / getWebhookInfo failed: the type only, never text
        print(
            f"eventer-agent: {TELEGRAM_UNREACHABLE.format(error=type(error).__name__)}",
            file=sys.stderr,
        )
        return 1  # on Render: the service restarts and tries again
    return 0


if __name__ == "__main__":
    sys.exit(main())
