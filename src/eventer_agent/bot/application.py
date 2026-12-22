"""Builds the python-telegram-bot Application: the token, which handler gets which update,
and the front desk the handlers share (in bot_data)."""

import logging
from typing import cast

from telegram import BotCommand, BotCommandScopeChat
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
# A NEW private message that isn't text: voice, photo, sticker, file, location... (service
# messages like "pinned" aren't from a person). B7's receipt photos will take photos first.
PRIVATE_NOT_TEXT = filters.UpdateType.MESSAGE & PRIVATE & ~filters.TEXT & ~filters.StatusUpdate.ALL
# The update kinds Telegram sends us - the SAME list for polling (`run`) and the webhook
# (`serve`), so whatever works locally also arrives on Render. A handler for another kind
# (B3: ChatMemberHandler for "added to a group") must add it here; a test fails until it does.
ALLOWED_UPDATES = ["message", "callback_query"]


def menu_commands(lang: Lang, *, host: bool = False) -> list[BotCommand]:
    """What Telegram's "Menu" button lists. /start brings the buttons back (the keyboard);
    /spotify only in the host's own chat (`host`), and only when the bot has music."""
    texts = TEXTS[lang]
    commands = [
        BotCommand("start", texts.cmd_start),
        BotCommand("help", texts.cmd_help),
        BotCommand("reset", texts.cmd_reset),
        BotCommand("forget", texts.cmd_forget),
    ]
    if host:
        commands.append(BotCommand("spotify", texts.cmd_spotify))
    return commands


async def _host_menu(app: Application, owner: int, *, music: bool) -> None:
    """The host's own chat: the menu with /spotify while the bot has music - and without
    music, his chat's own menu is deleted (Telegram keeps chat menus: a /spotify would
    stay and answer "not set up"). A chat's menu wins over the default, per language too.
    Telegram refuses a chat that never wrote to the bot: that only costs this menu."""
    scope = BotCommandScopeChat(owner)
    codes: tuple[tuple[Lang, str | None], ...] = (("en", None), ("he", "he"), ("ru", "ru"))
    try:
        for lang, code in codes:
            if music:
                await app.bot.set_my_commands(
                    menu_commands(lang, host=True), scope=scope, language_code=code
                )
            else:
                await app.bot.delete_my_commands(scope=scope, language_code=code)
    except TelegramError as error:
        log.warning("host menu not set: error=%s", type(error).__name__)


async def set_menu(app: Application) -> None:
    """At startup: the command menu and the bot's profile texts in each language (English
    for every other one); the host's chat gets its own menu with /spotify (S1). A failure
    only costs that part, never the bot."""
    front = cast(Front | None, app.bot_data.get(handlers.FRONT))  # typed: a rename is caught
    owner = front.owner_id if front is not None else None
    music = front is not None and front.music
    try:
        await app.bot.set_my_commands(menu_commands("en"))
        for lang in ("he", "ru"):
            await app.bot.set_my_commands(menu_commands(lang), language_code=lang)
    except TelegramError as error:
        log.warning("command menu not set: error=%s", type(error).__name__)
    if owner is not None:
        await _host_menu(app, owner, music=music)
    try:
        profiles: tuple[tuple[Lang, str | None], ...] = (("en", None), ("he", "he"), ("ru", "ru"))
        for lang, code in profiles:
            texts = TEXTS[lang]
            await app.bot.set_my_description(texts.description, language_code=code)
            await app.bot.set_my_short_description(texts.about, language_code=code)
    except TelegramError as error:
        log.warning("bot profile not set: error=%s", type(error).__name__)


def acted_on(app: Application, update: object) -> bool:
    """Whether any registered handler takes this update - asked of the handlers
    themselves, so it can't drift from them (a new handler counts by itself). Updates no
    handler takes (an edited text, a group message today) must not take a place in a
    chat's line or trigger "one moment" (bot/updates.py)."""
    return any(handler.check_update(update) for group in app.handlers.values() for handler in group)


def build_application(telegram_token: str, front: Front) -> Application:
    def counts(update: object) -> bool:
        return acted_on(app, update)  # `app` is assigned below, before any update arrives

    app = (
        Application.builder()
        .token(telegram_token)
        # Several chats at once, each chat in order (bot/updates.py): one answer can take
        # minutes (Claude, a waking eventer-mcp), and nobody else must wait behind it.
        .concurrent_updates(ChatOrderedProcessor(counts=counts))
        .post_init(set_menu)
        .build()
    )
    app.bot_data[handlers.FRONT] = front
    app.add_handler(CommandHandler("start", handlers.start, filters=PRIVATE))
    app.add_handler(CommandHandler("help", handlers.help_command))
    # /reset in a group (who may restart the group's memory?) is B3's decision.
    app.add_handler(CommandHandler("reset", handlers.reset, filters=PRIVATE))
    app.add_handler(CommandHandler("forget", handlers.forget, filters=PRIVATE))
    # Not in the menu: only the host uses it, once.
    app.add_handler(CommandHandler("spotify", handlers.spotify, filters=PRIVATE))
    app.add_handler(CallbackQueryHandler(handlers.tapped, pattern=handlers.TAPS))
    app.add_handler(MessageHandler(PRIVATE_TEXT, handlers.chat))
    app.add_handler(MessageHandler(PRIVATE_NOT_TEXT, handlers.not_text))
    app.add_error_handler(handlers.on_error)
    return app
