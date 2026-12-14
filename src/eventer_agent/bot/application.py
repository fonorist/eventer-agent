"""Builds the python-telegram-bot Application: the token, which handler gets which update,
and the front desk the handlers share (in bot_data)."""

import logging
import re

from telegram import BotCommand, Update
from telegram.error import TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from eventer_agent.agent.texts import TEXTS, Lang
from eventer_agent.bot import handlers
from eventer_agent.bot.updates import ChatOrderedProcessor
from eventer_agent.front import Front

log = logging.getLogger(__name__)

# A NEW plain-text message in a private chat, not a /command. Edits are ignored: Telegram
# sends an edited message as a new update, and answering it again could repeat an action
# ("add 3 wines" twice). Groups are left alone until B3 (with privacy mode ON the bot only
# sees commands and mentions there anyway).
PRIVATE_TEXT = (
    filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE
)
# Signing up, joining and /forget only happen in a private chat: never in front of a group.
PRIVATE = filters.ChatType.PRIVATE


def menu_commands(lang: Lang) -> list[BotCommand]:
    """What Telegram's "Menu" button lists. /start isn't there: guests arrive by link."""
    texts = TEXTS[lang]
    return [
        BotCommand("help", texts.cmd_help),
        BotCommand("reset", texts.cmd_reset),
        BotCommand("forget", texts.cmd_forget),
    ]


async def set_menu(app: Application) -> None:
    """At startup: the command menu in each language (English for every other one).
    A failure only costs the menu, never the bot."""
    try:
        await app.bot.set_my_commands(menu_commands("en"))
        for lang in ("he", "ru"):
            await app.bot.set_my_commands(menu_commands(lang), language_code=lang)
    except TelegramError as error:
        log.warning("command menu not set: error=%s", type(error).__name__)


def acted_on(update: object) -> bool:
    """Updates a handler acts on: a NEW message (text or command) or a tap on one of our
    buttons. Edits and everything else are ignored, so they must never take a place in a
    chat's line or trigger "one moment" (bot/updates.py)."""
    if not isinstance(update, Update):
        return False
    if update.message is not None:
        return update.message.text is not None
    query = update.callback_query
    return query is not None and re.match(handlers.TAPS, query.data or "") is not None


def build_application(telegram_token: str, front: Front) -> Application:
    app = (
        Application.builder()
        .token(telegram_token)
        # Several chats at once, each chat in order (bot/updates.py): one answer can take
        # minutes (Claude, a waking eventer-mcp), and nobody else must wait behind it.
        .concurrent_updates(ChatOrderedProcessor(counts=acted_on))
        .post_init(set_menu)
        .build()
    )
    app.bot_data[handlers.FRONT] = front
    app.add_handler(CommandHandler("start", handlers.start, filters=PRIVATE))
    app.add_handler(CommandHandler("help", handlers.help_command))
    # /reset in a group (who may restart the group's memory?) is B3's decision.
    app.add_handler(CommandHandler("reset", handlers.reset, filters=PRIVATE))
    app.add_handler(CommandHandler("forget", handlers.forget, filters=PRIVATE))
    app.add_handler(CallbackQueryHandler(handlers.tapped, pattern=handlers.TAPS))
    app.add_handler(MessageHandler(PRIVATE_TEXT, handlers.chat))
    app.add_error_handler(handlers.on_error)
    return app
